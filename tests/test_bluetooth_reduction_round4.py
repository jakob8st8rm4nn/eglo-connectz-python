"""Round four: stale HCI packet dispatch and local behavior equivalence."""
import asyncio
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from awox._hci_monitor import HciMonitor
from awox.transport import GattChannel, GattOperation, OperationKind


def hci_packet(opcode, index, payload):
    return struct.pack('<HHH', opcode, index, len(payload)) + payload


def acl(att, *, incoming=True):
    payload = struct.pack('<HH', len(att), 4) + att
    return hci_packet(5 if incoming else 4, 3,
                      struct.pack('<HH', 7, len(payload)) + payload)


class ReductionRoundFour(unittest.IsolatedAsyncioTestCase):
    async def test_hci_multiple_values_cannot_cross_subscription_replacement(self):
        for reuse_callback in (False, True):
            with self.subTest(reuse_callback=reuse_callback):
                monitor = HciMonitor('AA:BB:CC:DD:EE:FF')
                monitor.feed(hci_packet(3, 3, bytes.fromhex('3e 0c 01 00 07 00 00 00') + monitor.peer))
                await monitor.select_adapter(3)
                original, replacement = [], []

                def first(value):
                    original.append(value)
                    if value == b'a':
                        monitor.unsubscribe()
                        monitor.subscribe(17, first if reuse_callback else replacement.append, Mock())
                        monitor.activation_pending = True
                        monitor.feed(acl(b'\x12\x12\x00\x01', incoming=False))

                monitor.subscribe(17, first, Mock())
                monitor.activation_pending = True
                monitor.feed(acl(b'\x12\x12\x00\x01', incoming=False))
                monitor.feed(acl(b'\x23\x12\x00\x01\x00a\x12\x00\x01\x00b'))
                self.assertEqual(original, [b'a'])
                self.assertEqual(replacement, [])
                monitor.feed(acl(b'\x1b\x12\x00c'))
                self.assertEqual(original, [b'a', b'c'] if reuse_callback else [b'a'])
                self.assertEqual(replacement, [] if reuse_callback else [b'c'])
                monitor.close()

    async def test_hci_multiple_values_deliver_without_replacement(self):
        monitor = HciMonitor('AA:BB:CC:DD:EE:FF')
        monitor.feed(hci_packet(3, 3, bytes.fromhex('3e 0c 01 00 07 00 00 00') + monitor.peer))
        await monitor.select_adapter(3)
        seen = []
        monitor.subscribe(17, seen.append, Mock())
        monitor.activation_pending = True
        monitor.feed(acl(b'\x12\x12\x00\x01', incoming=False))
        monitor.feed(acl(b'\x23\x12\x00\x01\x00a\x12\x00\x01\x00b'))
        self.assertEqual(seen, [b'a', b'b'])
        # A malformed tail still invalidates the entire packet.
        monitor.feed(acl(b'\x23\x12\x00\x01\x00c\x12'))
        self.assertEqual(seen, [b'a', b'b'])
        monitor.close()

    async def test_gatt_write_snapshot_and_notify_stop(self):
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        for factory in (None, getattr(asyncio, 'eager_task_factory', None)):
            with self.subTest(factory=factory):
                native = SimpleNamespace(connect=AsyncMock(), disconnect=AsyncMock(),
                    write=AsyncMock(), start_notify=AsyncMock(), stop_notify=AsyncMock())
                channel = GattChannel(native)
                await channel.connect(Mock())
                try:
                    loop.set_task_factory(factory)
                    data = bytearray(b'abc')
                    await channel.execute(GattOperation(OperationKind.WRITE, 'test', data))
                    native.write.assert_awaited_once_with('test', b'abc', True)
                    received = Mock()
                    await channel.execute(GattOperation(OperationKind.ENABLE_NOTIFY, 'TEST'), received)
                    callback = native.start_notify.await_args.args[1]
                    callback(b'fresh')
                    await channel.execute(GattOperation(OperationKind.DISABLE_NOTIFY, 'test'))
                    callback(b'stale')
                    received.assert_called_once_with(b'fresh')
                    native.stop_notify.assert_awaited_once_with('test')
                    self.assertTrue(channel.active)
                finally:
                    loop.set_task_factory(original_factory)
                    await channel.close()

    async def test_detached_proxy_unsubscribe_keeps_new_registration(self):
        from awox.esphome_proxy import ESPHomeProxy

        proxy = ESPHomeProxy('offline.example')
        new_cancel, other_cancel = Mock(), Mock()

        def register_during_cleanup():
            proxy._unregister_per_address['replacement'] = new_cancel

        proxy._unregister_per_address = {'first': register_during_cleanup,
                                         'second': other_cancel}
        proxy._stop_advertisement_callbacks()
        other_cancel.assert_called_once_with()
        new_cancel.assert_not_called()
        self.assertEqual(proxy._unregister_per_address, {'replacement': new_cancel})
        proxy._stop_advertisement_callbacks()
        new_cancel.assert_called_once_with()
        self.assertEqual(proxy._unregister_per_address, {})
        # Seeding without a Bluetooth manager must be a no-op.
        proxy._start_advertisement_callbacks()
        self.assertEqual(proxy._unregister_per_address, {})
