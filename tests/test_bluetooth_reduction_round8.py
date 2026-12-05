"""Round eight: strict BlueZ descriptor-read boundary (offline)."""
import asyncio
import unittest
from unittest.mock import Mock

from awox.frames import NOTIFY_UUID
import test_bluez_transport as fixtures


class ReductionRoundEight(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.BleakTransportTests.asyncSetUp

    async def reset_subscription(self):
        await self.transport.disconnect()
        await self.transport.connect(Mock())
        await self.transport.discover_services()
        self.client.start_notify.reset_mock(side_effect=True)
        self.client.stop_notify.reset_mock(side_effect=True)
        self.client.read_gatt_descriptor.reset_mock(side_effect=True)
        self.monitor.reset_mock()

    async def test_malformed_initial_descriptor_is_not_confirmation(self):
        for value in (list(b'Status'), tuple(b'Status')):
            with self.subTest(value=type(value).__name__):
                await self.reset_subscription()
                self.client.read_gatt_descriptor.return_value = value
                await self.transport.start_notify(NOTIFY_UUID, Mock())
                self.client.start_notify.assert_awaited_once()
                self.monitor.subscribe.assert_not_called()

    async def test_malformed_retry_descriptor_is_not_confirmation(self):
        factories = [None]
        if hasattr(asyncio, 'eager_task_factory'):
            factories.append(asyncio.eager_task_factory)
        for factory in factories:
            with self.subTest(factory=factory):
                await self.reset_subscription()
                self.client.read_gatt_descriptor.side_effect = [b'\x00\x00', list(b'Status')]
                failure = RuntimeError('ATT error: 0x0e')
                failure.dbus_error = 'org.bluez.Error.Failed'
                self.client.start_notify.side_effect = failure
                loop = asyncio.get_running_loop()
                original = loop.get_task_factory()
                try:
                    loop.set_task_factory(factory)
                    with self.assertRaisesRegex(TypeError, 'GATT read result must be bytes-like'):
                        await self.transport.start_notify(NOTIFY_UUID, Mock())
                    self.monitor.subscribe.assert_not_called()
                    self.client.start_notify.assert_awaited_once()
                    self.assertIsNotNone(self.transport._notification)
                    self.assertFalse(self.transport._notification.valid)
                    await self.transport.stop_notify(NOTIFY_UUID)
                    self.client.stop_notify.assert_awaited_once_with(self.notify)
                    self.assertIsNone(self.transport._notification)
                finally:
                    loop.set_task_factory(original)

    async def test_valid_descriptor_buffers_keep_route_and_delivery(self):
        for value in (b'Status', bytearray(b'Status'), memoryview(b'Status'), b'\x00\x00'):
            with self.subTest(value=type(value).__name__, status=bytes(value) == b'Status'):
                await self.reset_subscription()
                self.client.read_gatt_descriptor.return_value = value
                received = Mock()
                await self.transport.start_notify(NOTIFY_UUID, received)
                if bytes(value) == b'Status':
                    self.client.start_notify.assert_not_awaited()
                    self.monitor.subscribe.assert_called_once()
                    self.monitor.subscribe.call_args.args[1](b'packet')
                else:
                    self.client.start_notify.assert_awaited_once()
                    self.monitor.subscribe.assert_not_called()
                    self.client.start_notify.call_args.args[1](self.notify, b'packet')
                received.assert_called_once_with(b'packet')

    async def test_unconfirmed_fallback_retains_native_cleanup(self):
        for proof in (b'\x00\x00', OSError('descriptor unavailable')):
            with self.subTest(proof=proof):
                await self.reset_subscription()
                self.client.read_gatt_descriptor.side_effect = [b'\x00\x00', proof]
                failure = RuntimeError('ATT error: 0x0e')
                failure.dbus_error = 'org.bluez.Error.Failed'
                self.client.start_notify.side_effect = failure
                expected = proof if isinstance(proof, Exception) else failure
                received = Mock()
                with self.assertRaises(type(expected)) as caught:
                    await self.transport.start_notify(NOTIFY_UUID, received)
                self.assertIs(caught.exception, expected)
                self.monitor.subscribe.assert_not_called()
                self.assertIsNotNone(self.transport._notification)
                self.assertFalse(self.transport._notification.valid)
                self.client.start_notify.call_args.args[1](self.notify, b'stale')
                received.assert_not_called()
                with self.assertRaisesRegex(RuntimeError, 'already subscribed'):
                    await self.transport.start_notify(NOTIFY_UUID, received)
                await self.transport.stop_notify(NOTIFY_UUID)
                self.client.stop_notify.assert_awaited_once_with(self.notify)
                self.assertIsNone(self.transport._notification)
                self.client.start_notify.side_effect = None
                self.client.read_gatt_descriptor.side_effect = None
                self.client.read_gatt_descriptor.return_value = b'\x00\x00'
                await self.transport.start_notify(NOTIFY_UUID, received)
                self.client.start_notify.call_args.args[1](self.notify, b'fresh')
                received.assert_called_once_with(b'fresh')

    async def test_confirmed_fallback_after_att_error_still_works(self):
        for proof in (b'Status', bytearray(b'Status'), memoryview(b'Status')):
            with self.subTest(proof=type(proof).__name__):
                await self.reset_subscription()
                self.client.read_gatt_descriptor.side_effect = [b'\x00\x00', proof]
                failure = RuntimeError('ATT error: 0x0e')
                failure.dbus_error = 'org.bluez.Error.Failed'
                self.client.start_notify.side_effect = failure
                received = Mock()
                await self.transport.start_notify(NOTIFY_UUID, received)
                self.client.start_notify.assert_awaited_once()
                self.monitor.subscribe.assert_called_once()
                self.client.start_notify.call_args.args[1](self.notify, b'stale')
                self.monitor.subscribe.call_args.args[1](b'fresh')
                received.assert_called_once_with(b'fresh')
                await self.transport.stop_notify(NOTIFY_UUID)
                self.client.stop_notify.assert_not_awaited()
                self.monitor.unsubscribe.assert_called_once()

    async def test_native_callback_is_suppressed_during_fallback_verification(self):
        received = Mock()
        failure = RuntimeError('ATT error: 0x0e')
        failure.dbus_error = 'org.bluez.Error.Failed'
        self.client.start_notify.side_effect = failure
        reads = 0

        async def read(_handle):
            nonlocal reads
            reads += 1
            if reads == 1:
                return b'\x00\x00'
            # Native StartNotify already failed; its locally retained callback
            # must not deliver while the descriptor proof is being obtained.
            self.client.start_notify.call_args.args[1](self.notify, b'stale')
            return b'Status'

        self.client.read_gatt_descriptor.side_effect = read
        await self.transport.start_notify(NOTIFY_UUID, received)
        received.assert_not_called()
        self.monitor.subscribe.call_args.args[1](b'fresh')
        received.assert_called_once_with(b'fresh')

    async def test_stop_during_verification_retains_and_releases_native_owner(self):
        factories = [None]
        if hasattr(asyncio, 'eager_task_factory'):
            factories.append(asyncio.eager_task_factory)
        for factory in factories:
            with self.subTest(factory=factory):
                await self.reset_subscription()
                entered, release = asyncio.Event(), asyncio.Event()
                failure = RuntimeError('ATT error: 0x0e')
                failure.dbus_error = 'org.bluez.Error.Failed'
                self.client.start_notify.side_effect = failure
                received = Mock()
                reads = 0

                async def read(_handle):
                    nonlocal reads
                    reads += 1
                    if reads == 1:
                        return b'\x00\x00'
                    entered.set()
                    await release.wait()
                    return b'Status'

                self.client.read_gatt_descriptor.side_effect = read
                loop = asyncio.get_running_loop()
                original = loop.get_task_factory()
                loop.set_task_factory(factory)
                task = asyncio.create_task(self.transport.start_notify(NOTIFY_UUID, received))
                try:
                    await asyncio.wait_for(entered.wait(), 1)
                    self.client.start_notify.call_args.args[1](self.notify, b'stale')
                    received.assert_not_called()
                    await self.transport.stop_notify(NOTIFY_UUID)
                    self.client.stop_notify.assert_awaited_once_with(self.notify)
                    self.assertIsNone(self.transport._notification)
                finally:
                    release.set()
                    result = await asyncio.gather(task, return_exceptions=True)
                    loop.set_task_factory(original)
                from awox.transport import ConnectionLost
                self.assertIsInstance(result[0], ConnectionLost)
                self.monitor.subscribe.assert_not_called()
                self.client.start_notify.side_effect = None
                self.client.read_gatt_descriptor.side_effect = None
                self.client.read_gatt_descriptor.return_value = b'\x00\x00'
                await self.transport.start_notify(NOTIFY_UUID, received)
                self.client.start_notify.call_args.args[1](self.notify, b'fresh')
                received.assert_called_once_with(b'fresh')

    async def test_failed_stop_during_verification_remains_retryable(self):
        from awox.transport import ConnectionLost
        factories = [None]
        if hasattr(asyncio, 'eager_task_factory'):
            factories.append(asyncio.eager_task_factory)
        for factory in factories:
            with self.subTest(factory=factory):
                await self.reset_subscription()
                entered, release = asyncio.Event(), asyncio.Event()
                failure = RuntimeError('ATT error: 0x0e')
                failure.dbus_error = 'org.bluez.Error.Failed'
                self.client.start_notify.side_effect = failure
                stop_error = RuntimeError('native stop failed')
                self.client.stop_notify.side_effect = [stop_error, None]
                received = Mock()
                reads = 0

                async def read(_handle):
                    nonlocal reads
                    reads += 1
                    if reads == 1:
                        return b'\x00\x00'
                    entered.set()
                    await release.wait()
                    return b'Status'

                self.client.read_gatt_descriptor.side_effect = read
                loop = asyncio.get_running_loop()
                original = loop.get_task_factory()
                loop.set_task_factory(factory)
                task = asyncio.create_task(self.transport.start_notify(NOTIFY_UUID, received))
                try:
                    await asyncio.wait_for(entered.wait(), 1)
                    with self.assertRaises(RuntimeError) as caught:
                        await self.transport.stop_notify(NOTIFY_UUID)
                    self.assertIs(caught.exception, stop_error)
                    registration = self.transport._notification
                    self.assertIsNotNone(registration)
                    self.assertFalse(registration.valid)
                    release.set()
                    with self.assertRaises(ConnectionLost):
                        await task
                    self.assertIs(self.transport._notification, registration)
                    self.monitor.subscribe.assert_not_called()
                    await self.transport.stop_notify(NOTIFY_UUID)
                    self.assertEqual(self.client.stop_notify.await_count, 2)
                    self.assertIsNone(self.transport._notification)
                    self.client.start_notify.call_args.args[1](self.notify, b'stale')
                    received.assert_not_called()
                finally:
                    release.set()
                    await asyncio.gather(task, return_exceptions=True)
                    loop.set_task_factory(original)
