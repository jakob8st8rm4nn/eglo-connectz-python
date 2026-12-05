"""Offline regressions for fixed targets, time validation and client cleanup."""
import asyncio
from types import SimpleNamespace
from unittest.mock import patch
import unittest
from _bleak_test_support import seed_client
from awox import is_valid_unicast_mesh_id
from awox.targets import MeshTarget
from awox.clock import build_time_with_timezone
from awox.timezone_rule import format_apk_fixed_timezone, format_apk_dst_timezone
from awox._bleak_client import _BleakClientTransport
from awox.transport import GattChannel, ConnectionLost
from test_timezone_rule import vienna_start, vienna_end

class NoEncode(str):

    def encode(self, *args, **kwargs):
        raise AssertionError('oversized string encoded')

class InputAndAddressBoundaries(unittest.TestCase):

    def test_public_unicast_mesh_id_validation(self):
        for value in (1, 0x7FFF, 0x8100, 0xFFFE):
            with self.subTest(value=value):
                self.assertTrue(is_valid_unicast_mesh_id(value))
        for value in (-1, 0, 0x8000, 0x8001, 0x80FF, 0xFFFF, 0x10000, True, 1.0, '1', None):
            with self.subTest(value=value):
                self.assertFalse(is_valid_unicast_mesh_id(value))

    def test_target_address_is_read_only(self):
        for address, replacement in ((32769, 65535), (65535, 32769)):
            target = MeshTarget(None, address)
            with self.assertRaises(AttributeError):
                target.destination = replacement
            self.assertEqual(target.destination, address)

    def test_rule_length_before_encoding(self):
        with self.assertRaises(ValueError):
            build_time_with_timezone(946684800000, NoEncode('A' * 4096))
        for rule in ('UTC0', 'A' * 30):
            self.assertIn(rule.encode(), build_time_with_timezone(946684800000, rule).plaintext)

    def test_zone_offset_bounds(self):
        for offset in (-64801, 64801, -70000, 70000):
            with self.assertRaises(ValueError):
                format_apk_fixed_timezone(offset)
            with self.assertRaises(ValueError):
                format_apk_dst_timezone('STD', offset, 'DST', vienna_start(), vienna_end())
        for offset in (-64800, 64800):
            self.assertIsInstance(format_apk_fixed_timezone(offset), str)
            format_apk_dst_timezone('STD', offset, 'DST', vienna_start(), vienna_end())

    def test_long_names_and_fallback(self):
        self.assertIsNone(format_apk_dst_timezone('A' * 4096, 3600, 'DST', vienna_start(), vienna_end()))
        expected = format_apk_dst_timezone('STD', 3600, 'DST', vienna_start(), vienna_end())
        self.assertEqual(format_apk_dst_timezone('A' * 4096 + '!', 3600, 'DST', vienna_start(), vienna_end()), expected)

    def test_gatt_timeout_overflow_is_value_error(self):
        with self.assertRaises(ValueError):
            GattChannel(None, operation_timeout=10 ** 1000)

class Client:

    def __init__(self, fail=False):
        self.fail = fail
        self.calls = 0
        self.is_connected = True
        self.started = asyncio.Event()
        self.release = None
        self.active = 0
        self.maximum_active = 0

    async def connect(self):
        self.is_connected = True

    async def disconnect(self):
        self.calls += 1
        self.active += 1
        self.maximum_active = max(self.maximum_active, self.active)
        try:
            self.started.set()
            if self.release is not None:
                await self.release.wait()
            if self.fail:
                raise OSError('simulated cleanup failure')
            self.is_connected = False
        finally:
            self.active -= 1

def transport():
    return _BleakClientTransport(SimpleNamespace(address='A4:C1:00:00:00:01', name='test'), client_factory=object)

def connector(t, factory):
    return patch.object(t, '_factory', side_effect=factory)

class CleanupTests(unittest.IsolatedAsyncioTestCase):

    async def test_late_failed_cleanup_is_retried(self):
        client = Client()
        started, release = (asyncio.Event(), asyncio.Event())

        async def late_connect():
            started.set()
            await release.wait()
            client.is_connected = True
            client.fail = True

        client.connect = late_connect
        t = transport()
        with connector(t, lambda *args, **kwargs: client):
            task = asyncio.create_task(t.connect(lambda _: None))
            await started.wait()
            await t.disconnect()
            release.set()
            with self.assertRaises(ConnectionLost):
                await task
            self.assertIs(t._owner.client, client)
            self.assertIsNone(t._client)
            client.fail = False
            await t.disconnect()
        # Early link close, failed late close, explicit successful retry.
        self.assertEqual(client.calls, 3)
        self.assertFalse(client.is_connected)
        self.assertIsNone(t._owner)

    async def test_overlapping_disconnects_retain_failed_client(self):
        t = transport()
        client = Client(fail=True)
        client.release = asyncio.Event()
        seed_client(t, client)
        first = asyncio.create_task(t.disconnect())
        await client.started.wait()
        second = asyncio.create_task(t.disconnect())
        await asyncio.sleep(0)
        client.release.set()
        results = await asyncio.gather(first, second, return_exceptions=True)
        self.assertTrue(all((isinstance(result, OSError) for result in results)))
        client.fail = False
        await t.disconnect()
        self.assertFalse(client.is_connected)
        self.assertEqual(client.maximum_active, 1)
        self.assertIsNone(t._owner)

    async def test_concurrent_success_closes_client_once(self):
        t = transport()
        client = Client()
        client.release = asyncio.Event()
        seed_client(t, client)
        first = asyncio.create_task(t.disconnect())
        await client.started.wait()
        second = asyncio.create_task(t.disconnect())
        await asyncio.sleep(0)
        client.release.set()
        await asyncio.gather(first, second)
        self.assertEqual(client.calls, 1)
        self.assertIsNone(t._owner)

    async def test_failed_old_close_prevents_second_physical_owner(self):
        t = transport()
        old, current = Client(fail=True), Client()
        establish_calls = []

        def establish(*args, **kwargs):
            establish_calls.append(1)
            return old if len(establish_calls) == 1 else current

        with connector(t, establish):
            await t.connect(lambda _: None)
            first_owner = t._owner
            with self.assertRaises(OSError):
                await t.connect(lambda _: None)
            self.assertIs(t._owner, first_owner)
            self.assertIsNone(t._client)
            self.assertEqual(establish_calls, [1])
            old.fail = False
            await t.connect(lambda _: None)
            self.assertFalse(old.is_connected)
            self.assertIs(t._owner.client, current)
            self.assertIsNot(t._owner, first_owner)
            await t.disconnect()
            self.assertFalse(current.is_connected)
            self.assertIsNone(t._owner)

    async def test_connect_waits_for_old_cleanup(self):
        t = transport()
        old, new = (Client(fail=True), Client())
        seed_client(t, old, phase="closing")
        calls = []

        def establish(*args, **kwargs):
            calls.append(1)
            return new
        with connector(t, establish):
            with self.assertRaises(OSError):
                await t.connect(lambda _: None)
            self.assertEqual(calls, [])
            old.fail = False
            await t.connect(lambda _: None)
            self.assertIs(t._client, new)
            await t.disconnect()
        self.assertEqual(calls, [1])

    async def test_cancelled_cleanup_remains_owned(self):
        t = transport()
        client = Client()
        client.release = asyncio.Event()
        seed_client(t, client)
        task = asyncio.create_task(t.disconnect())
        await client.started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIs(t._owner.client, client)
        self.assertIsNone(t._client)
        client.release.set()
        await t.disconnect()
        self.assertFalse(client.is_connected)
        self.assertIsNone(t._owner)

    async def test_replacement_waits_for_pending_connect_and_its_cleanup(self):
        t = transport()
        old, new = (Client(), Client())
        started, release = (asyncio.Event(), asyncio.Event())
        calls = 0

        async def late_connect():
            started.set()
            await release.wait()
            old.is_connected = True
            old.fail = True

        old.connect = late_connect

        def establish(*args, **kwargs):
            nonlocal calls
            calls += 1
            return old if calls == 1 else new
        with connector(t, establish):
            first = asyncio.create_task(t.connect(lambda _: None))
            try:
                await asyncio.wait_for(started.wait(), 1)
                with self.assertRaisesRegex(ConnectionLost, "attempt is still pending"):
                    await t.connect(lambda _: None)
                await t.disconnect()
                with self.assertRaisesRegex(ConnectionLost, "attempt is still pending"):
                    await t.connect(lambda _: None)
                self.assertEqual(calls, 1)
            finally:
                release.set()
                results = await asyncio.gather(first, return_exceptions=True)
            self.assertIsInstance(results[0], ConnectionLost)
            self.assertIs(t._owner.client, old)
            self.assertIsNone(t._client)
            old.fail = False
            await t.connect(lambda _: None)
            self.assertFalse(old.is_connected)
            self.assertIs(t._client, new)
            await t.disconnect()
            self.assertFalse(new.is_connected)

    async def test_overlapping_cleanup_calls_do_not_reclose_each_owner(self):
        t = transport()
        clients = [Client(), Client()]

        def establish(*args, **kwargs):
            return clients.pop(0)

        first, second = clients
        with connector(t, establish):
            for client in (first, second):
                await t.connect(lambda _: None)
                self.assertIs(t._owner.client, client)
                client.release = asyncio.Event()
                a = asyncio.create_task(t.disconnect())
                await client.started.wait()
                b = asyncio.create_task(t.disconnect())
                await asyncio.sleep(0)
                client.release.set()
                await asyncio.gather(a, b)
                self.assertEqual(client.calls, 1)
                self.assertIsNone(t._owner)
