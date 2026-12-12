"""Public outcome contract, using the existing encrypted fake GATT peer."""
import asyncio
import unittest
from dataclasses import FrozenInstanceError
from typing import get_type_hints

from awox import AwoXMeshSession, Lamp, Result, PresenceWritePart, ScheduleWritePart, routine_white_settings, ConnectionLost
from test_session_operations import FakeTransport, ID, MAC, CREDS


class ResultContract(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.transport = FakeTransport()
        self.mesh = AwoXMeshSession(lambda: self.transport, CREDS, {ID: MAC})
        await self.mesh.connect()
        self.lamp = self.mesh.lamp(ID)
        self.light = routine_white_settings(50, 50, power_on=True)

    async def asyncTearDown(self):
        await self.mesh.disconnect()

    def operations(self):
        light = self.light
        timer = ScheduleWritePart.timer(20, light, enabled=True)
        program = ScheduleWritePart.clock(3, 10, 0, light, enabled=True)
        night = [ScheduleWritePart.clock(i, 10, 0, light, enabled=True) for i in (5, 6)]
        dawn = [ScheduleWritePart.clock(i, 10, 0, light, enabled=True) for i in (7, 8)]
        presence = PresenceWritePart.create(light, enabled=True)
        return {
            'read_status': (), 'read_mesh_groups': (), 'set_mesh_groups': ((),),
            'read_power_cut_mode': (), 'set_power_cut_mode': ('on',),
            'read_schedule_part': (5,), 'read_timer': (), 'read_program': (),
            'read_nightlight': (), 'read_dawn_simulator': (), 'set_timer': (timer,),
            'set_program': (program,), 'set_nightlight': tuple(night),
            'set_dawn_simulator': tuple(dawn), 'read_presence_simulator': (),
            'set_presence_simulator': (presence,), 'read_pir_settings': (),
            'read_pir_luminosity_raw': (),
        }

    async def test_timeout_returns_result_for_every_public_request(self):
        for name, args in self.operations().items():
            for target, positional in ((self.lamp, args), (self.mesh, (ID, *args))):
                with self.subTest(method=name, target=type(target).__name__):
                    result = await getattr(target, name)(*positional, timeout=.005)
                    self.assertIsInstance(result, Result)
                    self.assertIs(result.success, False)
                    if name in ('set_timer', 'set_program', 'set_nightlight', 'set_dawn_simulator'):
                        self.assertIsNone(result.response.start_response)
                        self.assertFalse(result.response.end_sent)
                    else:
                        self.assertIsNone(result.response)
        self.assertEqual(await self.mesh.set_time_with_timezone(946684800000, 'UTC0', timeout=.005), Result(False, None))

    async def test_negative_positive_and_unknown_ack_keep_original_data(self):
        for opcode, name, args, suffix in (
            (0x42, 'set_power_cut_mode', ('on',), b''),
            (0x0C, 'set_mesh_groups', ((),), b''),
            (0x3B, 'set_presence_simulator', (PresenceWritePart.create(self.light, enabled=True),), b'\x3b\x01'),
        ):
            for code in (0, 1, 0x94, 0xFE):
                with self.subTest(name=name, code=code):
                    self.transport.reply = (opcode, b'\x34\x12' + bytes([code]) + suffix)
                    result = await getattr(self.lamp, name)(*args, timeout=.05)
                    self.assertIs(result.success, code == 0)
                    self.assertEqual(result.response.status_code, code)
        for code in (0, 0x94, 0xFE):
            self.transport.reply = (0x29, bytes((0, 0, code)))
            result = await self.mesh.set_time_with_timezone(946684800000, 'UTC0', timeout=.05)
            self.assertIs(result.success, code == 0)
            self.assertEqual(result.response.status_code, code)

    async def test_empty_zero_unknown_and_disabled_reads_are_successful(self):
        cases = (
            ('read_pir_luminosity_raw', (0x13, b'\0'), lambda r: r == 0),
            ('read_mesh_groups', (0x08, bytes.fromhex('34120000')), lambda r: r.group_addresses == ()),
            ('read_power_cut_mode', (0x43, bytes.fromhex('341200000000fe')), lambda r: r.mode is None),
            ('read_presence_simulator', (0x3C, bytes.fromhex('341201') + bytes(13)), lambda r: r.enabled is False),
            ('read_timer', (0x35, bytes.fromhex('341202810000ff0001144d0111')), lambda r: r.start.enabled is False),
        )
        for name, reply, check in cases:
            with self.subTest(name=name):
                self.transport.reply = reply
                result = await getattr(self.lamp, name)(timeout=.05)
                self.assertIs(result.success, True)
                self.assertTrue(check(result.response))

    async def test_failed_or_partial_reads_retain_diagnostics(self):
        self.transport.reply = (0x3C, bytes.fromhex('3412ff8201'))
        result = await self.lamp.read_presence_simulator(timeout=.05)
        self.assertFalse(result.success)
        self.assertEqual(result.response.error_code, 0x82)
        self.transport.reply = (0x35, bytes.fromhex('3412ff8205'))
        result = await self.lamp.read_schedule_part(5, timeout=.05)
        self.assertFalse(result.success)
        self.assertEqual(result.response.error_code, 0x82)
        self.transport.reply = (0x35, bytes.fromhex('341285810000ff0001144d0111'))
        result = await self.lamp.read_nightlight(timeout=.01)
        self.assertFalse(result.success)
        self.assertTrue(result.response.start.valid)
        self.assertIsNone(result.response.end)

    async def test_partial_write_preserves_first_ack_and_end_sent(self):
        start, end = self.operations()['set_nightlight']
        self.transport.reply = (0x33, bytes.fromhex('3412990005'))
        result = await self.lamp.set_nightlight(start, end, timeout=.01)
        self.assertFalse(result.success)
        self.assertTrue(result.response.start_response.requires_followup)
        self.assertTrue(result.response.end_sent)
        self.assertIsNone(result.response.end_response)

    async def test_exceptions_and_cancellation_remain_exceptions(self):
        with self.assertRaises(ValueError):
            await self.lamp.read_mesh_groups(timeout=0)
        task = asyncio.create_task(self.lamp.read_mesh_groups(timeout=1))
        await asyncio.sleep(.01)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await self.mesh.disconnect()
        with self.assertRaises(ConnectionLost):
            await self.lamp.read_mesh_groups(timeout=.01)

    def test_return_annotations_and_immutable_result(self):
        from typing import get_origin
        for name in self.operations():
            for cls in (Lamp, AwoXMeshSession):
                with self.subTest(method=name, cls=cls):
                    self.assertIs(get_origin(get_type_hints(getattr(cls, name))['return']), Result)
        self.assertIs(get_origin(get_type_hints(AwoXMeshSession.set_time_with_timezone)['return']), Result)
        value = Result(True, 0)
        with self.assertRaises(FrozenInstanceError):
            value.success = False
        with self.assertRaises(ValueError):
            Result(True, None)

    def test_result_truth_uses_success_not_payload(self):
        for value in (0, False, (), b'', 'response'):
            self.assertTrue(bool(Result(True, value)))
            self.assertFalse(bool(Result(False, value)))
        self.assertFalse(bool(Result(False, None)))
        diagnostic = Result(False, 'negative ACK')
        self.assertEqual(diagnostic.response, 'negative ACK')
