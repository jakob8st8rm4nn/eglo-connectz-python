"""Pure configuration comparisons, independent of transport and ACKs."""
from dataclasses import replace

import pytest
from awox import PirSettings, SceneConfig, power_cut_white_scene, power_cut_color_scene
from awox.power_cut import parse_power_cut_get_mode, power_cut_set_mode
from awox.pir import pir_settings_set


def power_read(code, scene=b'\xff\xee\xdd\xcc'):
    return parse_power_cut_get_mode(b'\x43\x34\x12' + scene + bytes([code]))


@pytest.mark.parametrize('code,mode', [(0,'on'),(1,'previous')])
def test_power_cut_inactive_scene_ignored(code, mode):
    for scene in (bytes(4), b'\x01\x32\x72\x01', b'\xff\xee\xdd\xcc'):
        read = power_read(code, scene)
        assert read.matches(mode)
        assert not read.matches('previous' if mode == 'on' else 'on')
        assert not read.matches(mode, scene)
        assert not read.matches('scene', scene)


@pytest.mark.parametrize('scene', [power_cut_white_scene(50, temperature_mired=370),
                                   power_cut_color_scene(70, 0, 255, 0),
                                   bytes.fromhex('01 ff ff ff')])
def test_power_cut_scene_exact(scene):
    read = power_read(2, scene)
    assert read.matches('scene', scene)
    for index in range(4):
        for bit in range(8):
            changed = bytearray(scene)
            changed[index] ^= 1 << bit
            assert not power_read(2, bytes(changed)).matches('scene', scene)
    assert not read.matches('scene')
    assert not read.matches('previous')


@pytest.mark.parametrize('mode,scene', [(None,None), ('bad',None), (2,None),
    ('scene',b''), ('scene',b'\x07\x32\x72\x01'),
    ('scene',bytearray(b'\x01\x32\x72\x01'))])
def test_power_cut_invalid_arguments(mode, scene):
    assert not power_read(2, b'\x01\x32\x72\x01').matches(mode, scene)


def test_power_cut_unknown_and_inconsistent_mode():
    read = power_read(255)
    assert not read.matches(None)
    assert not read.matches('previous')
    assert not replace(power_read(0), mode='previous').matches('previous')


@pytest.fixture
def settings():
    return PirSettings(SceneConfig(0, 20, temperature=40),
                       SceneConfig(1, 50, hue=120, saturation=.5),
                       5, 30, True, False, 2, 0xA0)


def test_pir_exact_readback_and_no_change_to_equality(settings):
    raw = settings.encode()
    read = PirSettings.decode(raw)
    assert settings.matches(read)
    assert read.raw_settings == raw
    assert settings.raw_settings is None
    assert settings == read
    assert hash(settings) == hash(read)
    assert repr(settings) == repr(read)


def test_pir_every_bit_is_compared(settings):
    raw = settings.encode()
    for index in range(9):
        for bit in range(8):
            changed = bytearray(raw)
            changed[index] ^= 1 << bit
            assert not settings.matches(PirSettings.decode(bytes(changed)))


def test_pir_white_decoder_loss_does_not_hide_difference(settings):
    raw = bytearray(settings.encode())
    raw[2] ^= 0x80
    read = PirSettings.decode(raw)
    assert read == settings
    assert read.encode() == settings.encode()
    assert not settings.matches(read)
    raw[2] ^= 0x80
    assert read.raw_settings != bytes(raw)  # immutable copy


@pytest.mark.parametrize('scene', [SceneConfig(0, 50, temperature=70),
    SceneConfig(1, 50, hue=123, saturation=.75),
    SceneConfig(2, 50, sequence_preset=4, sequence_fade_duration=1700,
                sequence_color_duration=3600)])
def test_pir_modes_compare_actual_encoded_request(settings, scene):
    write = replace(settings, nightlight=scene, motion=scene)
    read = PirSettings.decode(write.encode())
    assert write.matches(read)
    if scene.mode == 2:
        assert read.motion.sequence_color_duration == 8000
        raw = bytearray(write.encode())
        raw[7] = (raw[7] & 1) | (36 << 1)
        assert not write.matches(PirSettings.decode(raw))


def test_pir_missing_or_edited_readback_is_not_observation(settings):
    read = PirSettings.decode(settings.encode())
    assert not settings.matches(None)
    assert not settings.matches(settings)
    assert not settings.matches(settings.encode())
    edited = replace(read, timeout=31)
    assert edited.raw_settings is None
    assert not settings.matches(edited)
    assert not edited.matches(read)
    assert edited.matches(PirSettings.decode(edited.encode()))


def test_pir_invalid_write_cannot_match(settings):
    read = PirSettings.decode(settings.encode())
    assert not replace(settings, sensitivity=16).matches(read)
    assert not replace(settings, nightlight=SceneConfig(3,-1)).matches(read)


def test_pir_unknown_mode_raw_preserved(settings):
    raw = bytearray(settings.encode())
    raw[0] |= 3
    read = PirSettings.decode(raw)
    assert read.nightlight.mode == 3
    assert read.raw_settings == bytes(raw)
    assert not settings.matches(read)
