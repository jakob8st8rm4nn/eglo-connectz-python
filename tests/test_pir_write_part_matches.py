"""Pure exact-byte PIR comparisons; synthetic configurations, no device I/O."""
from dataclasses import replace

import pytest

from awox import PirSettings, PirWritePart
from awox.frames import query_frame
from awox.pir import pir_settings_set


# Nonzero reserved flags, white brightness high bit and unused white byte.
RAW = bytes.fromhex("94 21 bf f5 55 7f 75 cc ed")


def test_exact_pending_write_compares_all_72_bits():
    part = PirWritePart(RAW)
    assert part.matches(PirSettings.decode(RAW))
    for index in range(9):
        for bit in range(8):
            changed = bytearray(RAW)
            changed[index] ^= 1 << bit
            assert not part.matches(PirSettings.decode(changed)), (index, bit)


@pytest.mark.parametrize("modes", range(16))
def test_all_scene_mode_combinations_preserve_raw_comparison(modes):
    raw = bytes([0x90 | modes]) + RAW[1:]
    read = PirSettings.decode(raw)
    part = PirWritePart.from_read(read).with_changes(sensitivity=15)
    assert part.settings == bytes([0xF0 | modes]) + raw[1:]
    assert part.matches(PirSettings.decode(part.settings))
    assert not part.matches(read)
    assert pir_settings_set(part).plaintext == query_frame(b"\x11" + part.settings)
    assert read.raw_settings == raw


def test_decoded_value_equality_cannot_hide_unknown_bit_difference():
    read = PirSettings.decode(RAW)
    changed = bytearray(RAW)
    changed[2] ^= 0x80  # Legacy white decoder masks this bit.
    other = PirSettings.decode(changed)
    assert read == other
    assert not PirWritePart.from_read(read).matches(other)


def test_missing_and_non_observed_readbacks_do_not_match():
    read = PirSettings.decode(RAW)
    part = PirWritePart.from_read(read)
    edited = replace(read)  # Identical typed fields, no original wire bytes.
    assert edited == read
    assert edited.raw_settings is None
    for invalid in (None, RAW, bytearray(RAW), part, edited, object()):
        assert part.matches(invalid) is False
    assert part.matches(read) is True


def test_disabled_and_opaque_scene_bytes_are_not_ignored():
    raw = bytes.fromhex("ff 00 ff fe fd cc bb aa e0")
    read = PirSettings.decode(raw)
    assert not read.motion_enabled and not read.nightlight_enabled
    assert read.nightlight.mode == read.motion.mode == 3
    part = PirWritePart.from_read(read)
    assert part.matches(read)
    for index in (2, 3, 4, 5, 6, 7):
        modified = bytearray(raw)
        modified[index] ^= 0x01
        assert not part.matches(PirSettings.decode(modified))


def test_complete_config_can_be_built_without_original_bytes_or_apk_sliders():
    from awox import (pir_scene_with_changes, pir_timeout_raw,
                      epir_zm_brightness_raw, epir_zm_temperature_raw)
    night = pir_scene_with_changes(
        0, bytes(3), brightness_raw=epir_zm_brightness_raw(0, 20),
        temperature_raw=epir_zm_temperature_raw(370))
    motion = pir_scene_with_changes(
        1, bytes(3), brightness_raw=epir_zm_brightness_raw(1, 60),
        hue_raw=120, saturation_raw=100)
    part = PirWritePart(bytes(9)).with_changes(
        sensitivity=5, timeout=pir_timeout_raw(120),
        motion_enabled=True, nightlight_enabled=False, luminosity_threshold=3,
        nightlight_mode=0, nightlight_fields=night,
        motion_mode=1, motion_fields=motion)
    # Full nine bytes: modes/flags, both scenes including the disabled scene,
    # nominal firmware values (not APK brightness percentages), zero C8 high bits.
    assert part.settings == bytes.fromhex('54 0c 19 5b 00 3c 64 3c 0d')
    reading = PirSettings.decode(part.settings)
    assert part.matches(reading)
    assert reading.reserved_flags_raw == 0
    assert reading.motion_wire.hue_raw == 120
    assert reading.motion_wire.saturation_raw == 100
    assert reading.nightlight_wire.temperature_raw == epir_zm_temperature_raw(370)
