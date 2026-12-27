"""Validate the lamp convenience API without restricting the wire codec."""
import unittest

from awox import MAX_LAMP_GROUPS, AwoXMeshSession, is_valid_group_address, validate_lamp_groups
from awox import groups
from awox.frames import COMMAND_UUID, open_frame
from test_session_operations import CREDS, FakeTransport, ID, MAC


class LampGroups(unittest.TestCase):
    def test_native_group_boundaries(self):
        for address in (0x8000, 0x807F, 0x80FF):
            self.assertTrue(is_valid_group_address(address))
        for address in (False, None, "32768", 32768.0, 0, 0x7FFF, 0x8100, 0xFFFF):
            self.assertFalse(is_valid_group_address(address))

    def test_complete_ordered_membership_list(self):
        valid = [0x80FF, 0x8000, 0x8002, 0x8003, 0x8004, 0x8005, 0x8006]
        self.assertEqual(MAX_LAMP_GROUPS, len(valid))
        self.assertEqual(validate_lamp_groups(valid), tuple(valid))
        self.assertEqual(validate_lamp_groups(()), ())
        self.assertEqual(validate_lamp_groups(tuple(valid)), tuple(valid))
        for invalid in (
            valid + [0x8007], [0x8000, 0x8000], [0], [0xFFFF], [True],
            [32768.0], [0x9000], ["32768"], [[]],
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    validate_lamp_groups(invalid)
        for invalid in (None, {0x8000}, iter(valid)):
            with self.assertRaises(TypeError):
                validate_lamp_groups(invalid)

    def test_snapshot_validates_actual_entries_even_for_subclasses(self):
        class Expanded(list):
            def __iter__(self):
                return iter(range(0x8000, 0x8008))

        with self.assertRaises(ValueError):
            validate_lamp_groups(Expanded([0x8000]))

    def test_generic_codec_and_readback_remain_lossless(self):
        addresses = [0, 0x8001, 0x8001, 0x9000]
        self.assertEqual(groups.set_mesh_groups(ID, addresses).plaintext[3:],
                         bytes.fromhex("0c3412040000800180019000"))
        reply = bytes.fromhex("08341200040000018001800090")
        parsed = groups.parse_mesh_groups_get(reply)
        self.assertEqual(parsed.group_addresses, tuple(addresses))
        self.assertEqual(parsed.raw_response, reply)


class LampGroupWrites(unittest.IsolatedAsyncioTestCase):
    async def test_both_lamp_writes_validate_before_io(self):
        t = FakeTransport()
        async with AwoXMeshSession(lambda: t, CREDS, {ID: MAC}) as mesh:
            lamp = mesh.lamp(ID)
            t.writes.clear()
            for method in (lamp.write_mesh_groups, lamp.set_mesh_groups):
                for invalid in ([0], [0x8001, 0x8001], list(range(0x8000, 0x8008))):
                    with self.assertRaises(ValueError):
                        await method(invalid)
            self.assertEqual(t.writes, [])
            await lamp.write_mesh_groups([0x80FF, 0x8000])
            t.reply = (0x0C, ID.to_bytes(2, "little") + b"\x00")
            self.assertTrue((await lamp.set_mesh_groups([], timeout=.1)).success)
            self.assertEqual(
                [open_frame(t.key, data).data for char, data, _ in t.writes if char == COMMAND_UUID],
                [bytes.fromhex("0c34120280ff8000"), bytes.fromhex("0c341200")],
            )

    async def test_generic_session_keeps_protocol_level_groups(self):
        t = FakeTransport()
        async with AwoXMeshSession(lambda: t, CREDS, {ID: MAC}) as mesh:
            addresses = [0, 0x9000, 0x9000]  # Intentional raw values, not lamp policy.
            await mesh.write_mesh_groups(ID, addresses)
            t.reply = (0x0C, ID.to_bytes(2, "little") + b"\x00")
            self.assertTrue((await mesh.set_mesh_groups(ID, addresses, timeout=.1)).success)
            self.assertEqual(
                [open_frame(t.key, data).data for char, data, _ in t.writes if char == COMMAND_UUID],
                [bytes.fromhex("0c341203000090009000")] * 2,
            )
