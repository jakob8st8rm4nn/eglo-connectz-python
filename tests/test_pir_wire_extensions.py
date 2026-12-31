"""Offline byte-level tests of the PIR codec and individual session calls."""
import asyncio
from dataclasses import replace
import unittest

from awox import (
    AwoXMeshSession, PirSettings, PirWritePart, SceneConfig, pir_scene_with_changes,
    pir_timeout_raw, pir_timeout_seconds, epir_zm_temperature_mired, epir_zm_temperature_raw,
    epir_zm_brightness_percent, epir_zm_brightness_raw, epir_zm_illuminance_zcl,
)
from awox import pir
from awox.frames import COMMAND_UUID, open_frame, query_frame
from test_session_operations import CREDS, ID, MAC, FakeTransport

BASE = bytes.fromhex("50 02 BF F5 55 7F 75 CC ED")


class PirWireTests(unittest.TestCase):
    def test_lossless_settings_and_all_mode_bits(self):
        for mode_bits in range(16):
            raw = bytes([0x50 | mode_bits]) + BASE[1:]
            part = PirWritePart.from_read(PirSettings.decode(raw))
            self.assertEqual(part.settings, raw)
            self.assertEqual(part.with_changes().settings, raw)
            for sensitivity in range(16):
                for threshold in range(8):
                    for motion, night in ((False, False), (False, True), (True, False), (True, True)):
                        edited = part.with_changes(sensitivity=sensitivity, luminosity_threshold=threshold,
                                                   motion_enabled=motion, nightlight_enabled=night)
                        expected = bytes([(sensitivity << 4) | mode_bits]) + raw[1:8] + bytes([
                            (raw[8] & 0xE0) | (threshold << 2) | (night << 1) | motion,
                        ])
                        self.assertEqual(edited.settings, expected)
        self.assertEqual(PirWritePart.from_read(PirSettings.decode(BASE)).with_changes(sensitivity=8).settings,
                         bytes.fromhex("80 02 BF F5 55 7F 75 CC ED"))

    def test_all_raw_time_values_and_nominal_conversion(self):
        part = PirWritePart(BASE)
        for raw in range(256):
            edited = part.with_changes(timeout=raw)
            self.assertEqual(edited.settings[1], raw)
            self.assertEqual(edited.settings[2:], BASE[2:])
            seconds = pir_timeout_seconds(raw)
            self.assertEqual(seconds, raw * 10 if raw else None)
            if raw:
                self.assertEqual(pir_timeout_raw(seconds), raw)
        for bad in (0, 9, 119, 2560, -10, 10.0, True):
            with self.assertRaises(ValueError):
                pir_timeout_raw(bad)

    def test_validation(self):
        for bad in (b"", bytes(8), bytes(10), 9, "a" * 9):
            with self.assertRaises(ValueError):
                PirWritePart(bad)
        part = PirWritePart(BASE)
        with self.assertRaises(ValueError):
            PirWritePart.from_read(replace(PirSettings.decode(BASE), sensitivity=1))
        for args in (dict(sensitivity=16), dict(luminosity_threshold=8), dict(sensitivity=True),
                     dict(timeout=256), dict(nightlight_fields=bytes(2)), dict(motion_mode=1),
                     dict(nightlight_mode=4, nightlight_fields=bytes(3)),
                     dict(motion=SceneConfig(0, 50), motion_fields=bytes(3))):
            with self.assertRaises(ValueError):
                part.with_changes(**args)
        with self.assertRaises(TypeError):
            part.with_changes(motion_enabled=1)

    def test_independent_scene_field_edits(self):
        part = PirWritePart(BASE)
        night = pir_scene_with_changes(0, part.nightlight_fields, brightness_raw=127)
        changed = part.with_changes(nightlight_fields=night)
        self.assertEqual(changed.settings, bytes.fromhex("50 02 FF F5 55 7F 75 CC ED"))
        # Temperature field is the full byte; explicit write replaces that field only.
        self.assertEqual(pir_scene_with_changes(0, part.nightlight_fields, temperature_raw=117),
                         bytes.fromhex("BF 75 55"))
        rgb = bytes.fromhex("B2 9E FF")
        self.assertEqual(pir_scene_with_changes(1, rgb, brightness_raw=75), bytes.fromhex("CB 9E FF"))
        self.assertEqual(pir_scene_with_changes(1, rgb, hue_raw=120), bytes.fromhex("B2 1E 3C"))
        self.assertEqual(pir_scene_with_changes(1, rgb, saturation_raw=100), bytes.fromhex("B2 E4 FF"))
        self.assertEqual(pir_scene_with_changes(1, rgb, hue_raw=511, saturation_raw=127),
                         bytes.fromhex("B2 FF FF"))
        self.assertEqual(pir_scene_with_changes(2, bytes.fromhex("12 2A 5C"), sequence_fade_steps_raw=31),
                         bytes.fromhex("12 FA 5D"))
        self.assertEqual(pir_scene_with_changes(2, bytes.fromhex("12 2A 5D"), sequence_preset_raw=5,
                                               sequence_color_duration_raw=42),
                         bytes.fromhex("12 25 55"))
        for mode, args in ((0, dict(hue_raw=10)), (1, dict(temperature_raw=1)),
                           (3, dict(brightness_raw=1)), (1, dict(hue_raw=512)),
                           (2, dict(sequence_preset_raw=16))):
            with self.assertRaises(ValueError):
                pir_scene_with_changes(mode, rgb, **args)
        self.assertEqual(pir_scene_with_changes(3, rgb), rgb)

    def test_complete_replacement_and_generic_encoder_still_available(self):
        part = PirWritePart(BASE)
        scene = SceneConfig(1, 50, hue=120, saturation=.5)
        patched = part.with_changes(motion=scene)
        self.assertEqual(patched.settings[0], 0x54)
        self.assertEqual(patched.motion_fields, pir.encode_scene(scene))
        self.assertEqual(patched.nightlight_fields, part.nightlight_fields)
        raw = part.with_changes(motion_mode=3, motion_fields=b"\xff\xee\xdd")
        self.assertEqual(raw.settings[0], 0x5C)
        self.assertEqual(raw.motion_fields, b"\xff\xee\xdd")
        # No added scene support policy: generic sequence encoding remains available.
        seq = part.with_changes(motion=SceneConfig(2, 20, sequence_preset=1))
        self.assertEqual(seq.settings[0], 0x58)
        self.assertEqual(pir.pir_settings_set(part).plaintext, query_frame(b"\x11" + BASE))
        settings = PirSettings(SceneConfig(0, 20), SceneConfig(0, 50), 5, 30, True, False, 2)
        self.assertEqual(pir.pir_settings_set(settings).plaintext, query_frame(b"\x11" + settings.encode()))

    def test_firmware_unit_conversions(self):
        self.assertEqual([epir_zm_temperature_mired(x) for x in (0, 1, 63, 64, 117, 127)],
                         [153, 155, 302, 305, 430, 454])
        for raw in range(128):
            self.assertEqual(epir_zm_temperature_raw(epir_zm_temperature_mired(raw)), raw)
        for raw in range(256):
            expected = (3011, 10001, 13980, 16022, 18752, 30001)[raw - 1] if 1 <= raw <= 6 else 0xFFFF
            self.assertEqual(epir_zm_illuminance_zcl(raw), expected)
        self.assertEqual(epir_zm_brightness_raw(0, 100), 127)
        self.assertEqual(epir_zm_brightness_raw(0, 50), 64)
        self.assertEqual(epir_zm_brightness_raw(1, 10), 10)
        self.assertEqual(epir_zm_brightness_percent(0, 0xFF), 100)
        self.assertEqual(epir_zm_brightness_percent(1, 0xB2), 50)
        self.assertIsNone(epir_zm_brightness_percent(1, 127))
        self.assertIsNone(epir_zm_brightness_percent(3, 10))
        for bad in (-1, 256, True):
            with self.assertRaises(ValueError):
                epir_zm_illuminance_zcl(bad)

    def test_target_group_candidates_and_raw_uint16(self):
        self.assertEqual(pir.pir_target_group_get().plaintext, query_frame(b"\x10"))
        self.assertIsNone(pir.pir_target_group_get()._mesh_destination)
        for value in (0, 0x8000, 0x80AB, 0xFFFF):
            expected = value.to_bytes(2, 'little')
            frame = pir.pir_target_group_set(value)
            self.assertEqual(frame.plaintext, query_frame(b"\x0f" + expected))
            self.assertIsNone(frame._mesh_destination)
            self.assertEqual(pir.parse_pir_target_group(b"\x10" + expected + bytes(8)), value)
        for bad in (-1, 65536, True):
            with self.assertRaises(ValueError):
                pir.pir_target_group_set(bad)
        for bad in (b"", b"\x10\xff", b"\x0f\x12\x34"):
            with self.assertRaises(ValueError):
                pir.parse_pir_target_group(bad)


class PirSingleCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.peer = FakeTransport()
        self.mesh = AwoXMeshSession(lambda: self.peer, CREDS, {ID: MAC})
        await self.mesh.connect()
        self.peer.writes.clear()

    async def asyncTearDown(self):
        await self.mesh.disconnect()

    def commands(self):
        return [open_frame(self.peer.key, data).data for c, data, _ in self.peer.writes
                if c == COMMAND_UUID]

    async def test_write_only_exact_bytes_does_not_read_or_verify(self):
        part = PirWritePart(BASE).with_changes(sensitivity=8)
        await self.mesh.set_pir_settings(part)
        self.assertEqual(self.commands(), [b"\x11" + part.settings])
        await self.mesh.set_pir_settings(part)
        self.assertEqual(self.commands(), [b"\x11" + part.settings] * 2)

    async def test_group_read_is_one_local_command(self):
        self.peer.reply = (0x10, b"\xab\x80")
        result = await self.mesh.read_pir_target_group(timeout=.1)
        self.assertTrue(result.success)
        self.assertEqual(result.response, 0x80AB)
        self.assertEqual(self.commands(), [b"\x10"])
        self.peer.reply = (0x10, b"\0\0")
        result = await self.mesh.read_pir_target_group(timeout=.1)
        self.assertTrue(result.success)
        self.assertEqual(result.response, 0)

    async def test_group_write_is_one_command_without_read_or_ack(self):
        await self.mesh.set_pir_target_group(0x80AB)
        self.assertEqual(self.commands(), [b"\x0f\xab\x80"])
        await self.mesh.set_pir_target_group(0x80AB)
        self.assertEqual(self.commands(), [b"\x0f\xab\x80"] * 2)
        self.assertEqual(len(self.mesh._receipts), 0)

    async def test_group_timeout_no_retry(self):
        result = await self.mesh.read_pir_target_group(timeout=.01)
        self.assertFalse(result.success)
        self.assertIsNone(result.response)
        self.assertEqual(self.commands(), [b"\x10"])

    async def test_same_response_selector_serialized_by_existing_session(self):
        self.peer.reply = (0x10, b"\x02\x80")
        a, b = await asyncio.gather(self.mesh.read_pir_target_group(timeout=.1),
                                    self.mesh.read_pir_target_group(timeout=.1))
        self.assertEqual((a.response, b.response), (0x8002, 0x8002))
        self.assertEqual(self.commands(), [b"\x10", b"\x10"])

    async def test_explicit_settings_write_and_readback_match_mismatch_timeout(self):
        part = PirWritePart(BASE).with_changes(timeout=pir_timeout_raw(120))
        await self.mesh.set_pir_settings(part)
        self.assertEqual(self.commands(), [b'\x11' + part.settings])
        self.assertEqual(len(self.mesh._receipts), 0)
        self.assertTrue(all(response is True for c, _, response in self.peer.writes
                            if c == COMMAND_UUID))
        address = ID.to_bytes(2, 'little')
        self.peer.reply = (0x12, part.settings)
        match = await self.mesh.read_pir_settings(ID, timeout=.1)
        self.assertTrue(match.success and part.matches(match.response))
        self.peer.reply = (0x12, BASE)
        different = await self.mesh.read_pir_settings(ID, timeout=.1)
        self.assertTrue(different.success)
        self.assertFalse(part.matches(different.response))
        self.peer.reply = None
        missing = await self.mesh.read_pir_settings(ID, timeout=.01)
        self.assertFalse(missing.success)
        self.assertFalse(part.matches(missing.response))
        self.assertEqual(self.commands(), [b'\x11' + part.settings] +
                         [b'\x12' + address] * 3)

    async def test_raw_luminosity_is_not_filtered_or_interpreted_by_session(self):
        for raw in (0, 1, 6, 7, 255):
            self.peer.reply = (0x13, bytes([raw]))
            result = await self.mesh.read_pir_luminosity_raw(ID, timeout=.1)
            self.assertTrue(result.success)
            self.assertEqual(result.response, raw)
        self.peer.reply = None
        missing = await self.mesh.read_pir_luminosity_raw(ID, timeout=.01)
        self.assertFalse(missing.success)
        self.assertIsNone(missing.response)
        self.assertEqual(self.commands(), [b'\x13' + ID.to_bytes(2, 'little')] * 6)

    async def test_group_write_then_explicit_readback_has_no_implicit_ack_or_retry(self):
        self.peer.reply = (0x0F, b'\x00')  # Generic notification is not a tracked ACK.
        await self.mesh.set_pir_target_group(0x8004)
        self.assertEqual(self.commands(), [b'\x0f\x04\x80'])
        self.assertEqual(len(self.mesh._receipts), 0)
        self.peer.reply = (0x10, b'\x05\x80')
        result = await self.mesh.read_pir_target_group(timeout=.1)
        self.assertTrue(result.success)
        self.assertEqual(result.response, 0x8005)  # Actual raw value, not desired target.
        self.peer.reply = None
        missing = await self.mesh.read_pir_target_group(timeout=.01)
        self.assertFalse(missing.success)
        self.assertEqual(self.commands(), [b'\x0f\x04\x80', b'\x10', b'\x10'])
