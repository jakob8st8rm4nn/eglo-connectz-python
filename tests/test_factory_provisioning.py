import asyncio
import unittest
from awox import AwoXMeshSession, ConnectionLost, provisioning
from awox.frames import COMMAND_UUID, open_frame
from test_session_operations import FakeTransport, CREDS, MAC


class FactoryProvisioning(unittest.IsolatedAsyncioTestCase):
    async def test_factory_status_and_group_ack(self):
        t = FakeTransport()
        async with AwoXMeshSession(lambda: t, CREDS, {0: MAC}, direct_factory=True) as mesh:
            lamp = mesh.lamp(0)
            t.reply = (0x0C, b'\xff\xff\x00')
            self.assertTrue((await lamp.set_mesh_groups([], timeout=.05)).success)
            t.reply = (0x0C, b'\xff\xff\x01')
            self.assertFalse((await lamp.set_mesh_groups([], timeout=.05)).success)
            t.reply = (0x0C, b'\x34\x12\x00')
            self.assertFalse((await lamp.set_mesh_groups([], timeout=.01)).success)
            t.reply = (0x80, bytes.fromhex('00000100009620332211380101fe4d01ffff20'))
            self.assertTrue((await lamp.read_status(timeout=.05)).response.is_on)
            await lamp.request_status()
            self.assertEqual(open_frame(t.key, t.writes[-1][1]).data, bytes.fromhex("0a0000"))
            self.assertFalse(mesh._receipts)
            t.reply = (0x80, bytes.fromhex('00000100009620342211380101fe4d01ffff20'))
            self.assertIsNone((await lamp.read_status(timeout=.01)).response)
            t.reply = None
            await lamp.set_power(False)
            with self.assertRaises(ValueError):
                mesh.group(0)
        with self.assertRaises(ValueError):
            AwoXMeshSession(lambda: t, CREDS, {0: MAC})
        async with AwoXMeshSession(lambda: t, CREDS) as mesh:
            with self.assertRaises(ValueError):
                await mesh.request_status(0)
            with self.assertRaises(ValueError):
                await mesh.set_mesh_groups(0, [], timeout=.01)
        from awox import status_query
        with self.assertRaises(ValueError):
            status_query(0)

    async def test_completion_address_and_no_fallback(self):
        for address in (0x0292, 0x80ED, 0, 0xFFFF, None):
            with self.subTest(address=address):
                t = FakeTransport()
                async with AwoXMeshSession(lambda: t, CREDS) as mesh:
                    t.pair_response = b'\x07'
                    original = t.write
                    async def write(char, data, response):
                        await original(char, data, response)
                        if char == COMMAND_UUID and open_frame(t.key, data).data[0] == 4:
                            t.emit(0x0B, b'\x34\x12')
                            if address is not None:
                                t.emit(0x83, address.to_bytes(2, 'little'))
                    t.write = write
                    result = await mesh.provision(0, provisioning.ProvisioningSettings(CREDS, bytes(16)), timeout=.01)
                    self.assertEqual(result.completed, address is not None)
                    self.assertEqual(result.mesh_id, address)
                    self.assertFalse(mesh.connected)

    async def test_full_reprovision_with_current_credentials_and_zero_address(self):
        from awox.frames import PAIR_UUID
        t = FakeTransport()
        async with AwoXMeshSession(lambda: t, CREDS, {0: MAC}, direct_factory=True) as mesh:
            t.reply = (0x0C, b'\xff\xff\x00')
            self.assertTrue((await mesh.lamp(0).set_mesh_groups([], timeout=.05)).success)
            t.reply = None
            t.pair_response = b'\x07'
            original = t.write
            opcodes = []
            async def write(char, data, response):
                await original(char, data, response)
                if char == COMMAND_UUID:
                    opcode = open_frame(t.key, data).data[0]
                    opcodes.append(opcode)
                    if opcode == 4:
                        t.emit(0x83, b'\xc7\x0d\x01')
            t.write = write
            result = await mesh.provision(0, provisioning.ProvisioningSettings(CREDS, bytes(16)), groups=None, provisioning_byte=0x20, timeout=.05)
            self.assertTrue(result.completed)
            self.assertEqual(result.mesh_id, 0x0DC7)
            self.assertEqual(opcodes, [3, 4])
            self.assertEqual([data[0] for char, data, _ in t.writes if char == PAIR_UUID], [0x0C, 4, 5])
            self.assertFalse(mesh.connected)

    async def test_disconnect_timeout_validated_before_writes(self):
        t = FakeTransport()
        async with AwoXMeshSession(lambda: t, CREDS) as mesh:
            t.writes.clear()
            for value in (0, -1, float("nan"), float("inf"), True, "10"):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    await mesh.provision(0, provisioning.ProvisioningSettings(CREDS, bytes(16)),
                                         disconnect_timeout=value)
                self.assertEqual(t.writes, [])
                self.assertTrue(mesh.connected)

    async def test_disconnect_timeout_leaves_cleanup_owned(self):
        started, release = asyncio.Event(), asyncio.Event()

        class SlowDisconnect(FakeTransport):
            async def disconnect(self):
                started.set()
                await release.wait()
                await super().disconnect()

        t = SlowDisconnect()
        mesh = AwoXMeshSession(lambda: t, CREDS)
        await mesh.connect()
        t.pair_response = b'\x07'
        t.reply = (0x83, b'\x34\x12')
        try:
            with self.assertRaises(asyncio.TimeoutError):
                await mesh.provision(0, provisioning.ProvisioningSettings(CREDS, bytes(16)),
                                     disconnect_timeout=.02)
            self.assertTrue(started.is_set())
            self.assertFalse(mesh.connected)
            with self.assertRaises(ConnectionLost):
                await mesh.connect()
            self.assertEqual(t.disconnects, 0)
        finally:
            release.set()
            await mesh.disconnect(wait_for_cleanup=True)
        self.assertEqual(t.disconnects, 1)
        self.assertFalse(t.connected)

    async def test_cancel_during_timed_cleanup_keeps_cleanup_owned(self):
        started, release = asyncio.Event(), asyncio.Event()

        class SlowDisconnect(FakeTransport):
            async def disconnect(self):
                started.set()
                await release.wait()
                await super().disconnect()

        t = SlowDisconnect()
        mesh = AwoXMeshSession(lambda: t, CREDS)
        await mesh.connect()
        t.pair_response = b'\x07'
        t.reply = (0x83, b'\x34\x12')
        attempt = asyncio.create_task(mesh.provision(
            0, provisioning.ProvisioningSettings(CREDS, bytes(16)), disconnect_timeout=5,
        ))
        try:
            await asyncio.wait_for(started.wait(), 1)
            attempt.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await attempt
            self.assertFalse(mesh.connected)
            with self.assertRaises(ConnectionLost):
                await mesh.connect()
        finally:
            release.set()
            await mesh.disconnect(wait_for_cleanup=True)
        self.assertEqual(t.disconnects, 1)

    async def test_disconnect_timeout_is_separate_from_completion_window(self):
        t = FakeTransport()
        async with AwoXMeshSession(lambda: t, CREDS) as mesh:
            t.pair_response = b'\x07'
            original = t.write

            async def write(char, data, response):
                await original(char, data, response)
                if char == COMMAND_UUID and open_frame(t.key, data).data[0] == 4:
                    asyncio.get_running_loop().call_later(.06, t.emit, 0x83, b'\x34\x12')

            t.write = write
            result = await mesh.provision(0, provisioning.ProvisioningSettings(CREDS, bytes(16)),
                                          timeout=.5, disconnect_timeout=.02)
            self.assertTrue(result.completed)
            self.assertEqual(result.mesh_id, 0x1234)
            self.assertFalse(mesh.connected)

    async def test_explicit_login_rejection_is_distinct(self):
        from awox import CredentialsRejected
        for response, expected in ((b'\x0e', CredentialsRejected), (b'\x00', ValueError)):
            t = FakeTransport()
            t.pair_response = response
            mesh = AwoXMeshSession(lambda: t, CREDS)
            with self.assertRaises(expected) as ctx:
                await mesh.connect()
            self.assertIs(type(ctx.exception), expected)
            self.assertFalse(mesh.connected)
