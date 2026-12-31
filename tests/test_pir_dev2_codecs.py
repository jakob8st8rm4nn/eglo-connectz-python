"""Pure wire-field views and the tightly scoped EPIR-Zm advertisement candidate.

The advertisement template is from APK 1.14.12, EPIR-Zm HW 4.64 /
FW 3.0.2_1610 (file offset 0x2CE4C). Inserted byte values are synthetic,
not captured battery measurements. No communication is performed.
"""
from dataclasses import FrozenInstanceError, replace
import unittest

from awox import AdvertisementRecord, PirSceneFields, PirSettings, PirWritePart, SceneConfig
from awox import pir
from awox.pir import pir_scene_with_changes


# Firmware template, not an actual received advertisement.
TEMPLATE = bytes.fromhex(
    "1e ff 60 01 58 20 00 00 00 00 03 00 02 00 00 04 40 00 "
    "00 00 00 00 00 00 00 00 00 00 00 00 00"
)


class PirSceneFieldsTests(unittest.TestCase):
    def test_white_reads_full_temperature_byte_and_preserves_flags(self):
        scene = PirSceneFields(0, b"\xbf\xf5\x55")
        self.assertEqual(scene.brightness_raw, 63)
        self.assertEqual(scene.temperature_raw, 245)
        self.assertIsNone(scene.hue_raw)
        self.assertIsNone(scene.saturation_raw)
        self.assertIsNone(scene.sequence_preset_raw)
        self.assertIsNone(scene.sequence_fade_steps_raw)
        self.assertIsNone(scene.sequence_color_duration_raw)
        self.assertEqual(scene.fields, b"\xbf\xf5\x55")
        self.assertEqual(pir_scene_with_changes(scene.mode, scene.fields,
                         temperature_raw=scene.temperature_raw,
                         brightness_raw=scene.brightness_raw), scene.fields)

    def test_rgb_all_encoded_hues_saturations_brightness_and_high_bit(self):
        # Exhaustive over each field, independently seeded with nonzero other fields.
        for value in range(512):
            fields = pir_scene_with_changes(1, b"\xfe\x55\x77", hue_raw=value)
            scene = PirSceneFields(1, fields)
            self.assertEqual(scene.hue_raw, value)
            self.assertEqual(scene.brightness_raw, 126)
            self.assertEqual(scene.saturation_raw, 85)
            self.assertIsNone(scene.temperature_raw)
            self.assertEqual(scene.fields[0], 0xfe)
        for value in range(128):
            fields = pir_scene_with_changes(1, b"\xff\x83\x90",
                                            brightness_raw=value, saturation_raw=value)
            scene = PirSceneFields(1, fields)
            self.assertEqual(scene.brightness_raw, value)
            self.assertEqual(scene.saturation_raw, value)
            self.assertEqual(scene.hue_raw, 289)
            self.assertTrue(fields[0] & 0x80)

    def test_white_all_encoded_temperature_and_brightness(self):
        for value in range(256):
            fields = pir_scene_with_changes(0, b"\xe7\x22\xab",
                                            temperature_raw=value, brightness_raw=value & 127)
            scene = PirSceneFields(0, fields)
            self.assertEqual(scene.temperature_raw, value)
            self.assertEqual(scene.brightness_raw, value & 127)
            self.assertEqual(fields, bytes((value | 128, value, 0xab)))

    def test_sequence_wire_ranges_and_unrecognized_mode(self):
        for value in range(256):
            fields = pir_scene_with_changes(
                2, b"\0\0\0", brightness_raw=value,
                sequence_preset_raw=value & 15, sequence_fade_steps_raw=value & 31,
                sequence_color_duration_raw=value & 127)
            scene = PirSceneFields(2, fields)
            self.assertEqual(scene.brightness_raw, value)
            self.assertEqual(scene.sequence_preset_raw, value & 15)
            self.assertEqual(scene.sequence_fade_steps_raw, value & 31)
            self.assertEqual(scene.sequence_color_duration_raw, value & 127)
            self.assertIsNone(scene.hue_raw)
            self.assertIsNone(scene.saturation_raw)
            self.assertIsNone(scene.temperature_raw)
        opaque = PirSceneFields(3, b"\xff\xfe\xfd")
        for field in ("brightness_raw", "temperature_raw", "hue_raw", "saturation_raw",
                      "sequence_preset_raw", "sequence_fade_steps_raw",
                      "sequence_color_duration_raw"):
            self.assertIsNone(getattr(opaque, field))
        self.assertEqual(opaque.fields, b"\xff\xfe\xfd")

    def test_read_and_write_views_and_compatibility(self):
        for modes in range(16):
            raw = bytes([0x50 | modes]) + bytes.fromhex("02 bf f5 55 7f 75 cc ed")
            read = PirSettings.decode(raw)
            write = PirWritePart.from_read(read)
            self.assertEqual(read.nightlight_wire, PirSceneFields(modes & 3, raw[2:5]))
            self.assertEqual(read.motion_wire, PirSceneFields(modes >> 2, raw[5:8]))
            self.assertEqual(read.nightlight_wire, write.nightlight_wire)
            self.assertEqual(read.motion_wire, write.motion_wire)
            self.assertEqual(write.with_changes(timeout=255).motion_wire, write.motion_wire)
            self.assertEqual(read.nightlight, pir.decode_scene(modes & 3, raw[2:5]))
            self.assertEqual(read.motion, pir.decode_scene(modes >> 2, raw[5:8]))
            self.assertIsNone(replace(read, timeout=1).motion_wire)
        constructed = PirSettings(SceneConfig(0, 50), SceneConfig(1, 50),
                                  5, 2, True, False, 4)
        self.assertIsNone(constructed.nightlight_wire)
        self.assertIsNone(constructed.motion_wire)

    def test_raw_scene_validation_and_immutable_snapshot(self):
        raw = bytearray(b"\x80\xff\x55")
        scene = PirSceneFields(0, raw)
        raw[1] = 0
        self.assertEqual(scene.temperature_raw, 255)
        with self.assertRaises(FrozenInstanceError):
            scene.mode = 1
        for mode, fields in ((True, b"abc"), (4, b"abc"), (-1, b"abc"),
                             (0, b"ab"), (0, b"abcd"), (0, 3), (0, "abc")):
            with self.assertRaises((ValueError, TypeError)):
                PirSceneFields(mode, fields)

    def test_target_group_exact_frames_differ_from_lamp_membership(self):
        from awox.groups import get_mesh_groups, set_mesh_groups
        from awox.frames import query_frame
        self.assertEqual(pir.pir_target_group_get().plaintext, bytes.fromhex("02 12 01 10"))
        self.assertEqual(pir.pir_target_group_set(0x80ab).plaintext,
                         bytes.fromhex("02 30 03 0f ab 80"))
        self.assertEqual(get_mesh_groups(0x1234).plaintext,
                         query_frame(bytes.fromhex("08 34 12 00 00 00")))
        self.assertEqual(set_mesh_groups(0x1234, [0x80ab]).plaintext,
                         query_frame(bytes.fromhex("0c 34 12 01 80 ab")))
        self.assertNotEqual(pir.pir_target_group_get().plaintext, get_mesh_groups(0x1234).plaintext)
        self.assertNotEqual(pir.pir_target_group_set(0x80ab).plaintext,
                            set_mesh_groups(0x1234, [0x80ab]).plaintext)


class PirAdvertisementCandidateTests(unittest.TestCase):
    def test_all_raw_byte_values_via_raw_and_manufacturer_paths(self):
        for value in range(256):
            packet = bytearray(TEMPLATE)
            packet[18] = value
            raw = AdvertisementRecord.from_bytes(packet)
            structured = AdvertisementRecord.from_manufacturer_data(0x0160, packet[4:])
            self.assertEqual(raw.epir_zm_battery_candidate_raw, value)
            self.assertEqual(structured.epir_zm_battery_candidate_raw, value)
            self.assertIsNone(raw.light_state)
            self.assertEqual(raw.manufacturer[16], value)
            self.assertEqual(raw.provisioning_byte, 0)

    def test_only_exact_candidate_layout_and_advertised_version(self):
        for index, value in ((2, 0xcc), (4, 0x96), (5, 0), (5, 0x30),
                             (10, 4), (11, 1), (12, 3), (15, 5), (16, 63)):
            packet = bytearray(TEMPLATE)
            packet[index] = value
            self.assertIsNone(AdvertisementRecord.from_bytes(packet).epir_zm_battery_candidate_raw)
        self.assertIsNone(AdvertisementRecord.from_bytes(b"").epir_zm_battery_candidate_raw)
        self.assertIsNone(AdvertisementRecord.from_bytes(TEMPLATE[:-1]).epir_zm_battery_candidate_raw)
        for payload in (TEMPLATE[4:-1], TEMPLATE[4:] + b"\0"):
            self.assertIsNone(AdvertisementRecord.from_manufacturer_data(
                0x0160, payload).epir_zm_battery_candidate_raw)

    def test_candidate_not_read_from_provisioning_byte_or_normalized_data(self):
        packet = bytearray(TEMPLATE)
        packet[17] = 0x99
        packet[18] = 0x42
        decoded = AdvertisementRecord.from_bytes(packet)
        self.assertEqual(decoded.provisioning_byte, 0x99)
        self.assertEqual(decoded.epir_zm_battery_candidate_raw, 0x42)
        self.assertEqual(replace(decoded, normalized_manufacturer=b"\xff" * 29)
                         .epir_zm_battery_candidate_raw, 0x42)
