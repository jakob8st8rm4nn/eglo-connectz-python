from awox import power_cut_color_scene, power_cut_white_scene
import pytest


@pytest.mark.parametrize("brightness, temperature, expected", [
    (0, 0, "01 00 99 00"),     # 153 mired
    (50, 50, "01 32 30 01"),   # 303.5 rounds to 304 mired
    (100, 100, "01 64 c6 01"), # 454 mired
])
def test_white_power_cut_scene_bytes(brightness, temperature, expected):
    assert power_cut_white_scene(brightness, temperature) == bytes.fromhex(expected)


@pytest.mark.parametrize("brightness, rgb, expected", [
    (0, (255, 0, 0), "03 00 00 fe"),
    (50, (0, 255, 0), "03 32 54 fe"),
    (100, (0, 0, 255), "03 64 a9 fe"),
    (100, (127, 127, 127), "03 64 00 00"),
])
def test_color_power_cut_scene_bytes(brightness, rgb, expected):
    assert power_cut_color_scene(brightness, *rgb) == bytes.fromhex(expected)


@pytest.mark.parametrize("value", [-1, 101, True, 50.0])
def test_power_cut_scene_rejects_invalid_percentages(value):
    with pytest.raises(ValueError, match="brightness"):
        power_cut_white_scene(value, 50)
    with pytest.raises(ValueError, match="temperature"):
        power_cut_white_scene(50, value)
    with pytest.raises(ValueError, match="brightness"):
        power_cut_color_scene(value, 255, 0, 0)


@pytest.mark.parametrize("rgb", [(-1, 0, 0), (0, 256, 0), (0, 0, True)])
def test_color_power_cut_scene_rejects_invalid_rgb(rgb):
    with pytest.raises(ValueError):
        power_cut_color_scene(50, *rgb)


def test_power_cut_edit_preserves_every_color_byte():
    from awox import power_cut_scene_with_changes
    # Includes sentinel/unknown values; an unrelated edit must preserve them.
    for flag in (1, 3):
        for c2 in range(256):
            for c3 in range(256):
                raw = bytes((flag, 255, c2, c3))
                assert power_cut_scene_with_changes(raw, brightness_percent=50) == bytes((flag, 50, c2, c3))
        assert power_cut_scene_with_changes(raw) == raw


@pytest.mark.parametrize('scene', [bytes.fromhex('01 ff 72 01'), bytes.fromhex('03 fe ff ff')])
def test_power_cut_edit_uses_builder_encoding(scene):
    from awox import power_cut_scene_with_changes, power_cut_hs_scene
    for p in range(101):
        for bounds in (None, (2700, 6500)):
            kw = dict(temperature_percent=p, temperature_range_kelvin=bounds)
            assert power_cut_scene_with_changes(scene, brightness_percent=50, **kw) == power_cut_white_scene(50, **kw)
    for rgb in [(0, 255, 0), (12, 24, 56), (255, 255, 0), (0, 0, 0)]:
        assert power_cut_scene_with_changes(scene, brightness_percent=50, rgb=rgb) == power_cut_color_scene(50, *rgb)
    for hs in [(120, 100), (359.9, 99.9), (360, 0)]:
        assert power_cut_scene_with_changes(scene, brightness_percent=50, hs=hs) == power_cut_hs_scene(50, *hs)
    assert power_cut_scene_with_changes(scene, temperature_kelvin=2700) == bytes((1, scene[1], 0x72, 1))
    assert power_cut_scene_with_changes(scene, temperature_mired=370) == bytes((1, scene[1], 0x72, 1))


@pytest.mark.parametrize('kwargs', [dict(brightness_percent=x) for x in (None, -1, 101, True, 50.0)] + [
    dict(temperature_kelvin=2700, temperature_percent=50),
    dict(temperature_range_kelvin=(2700, 6500)),
    dict(temperature_percent=50, temperature_range_kelvin=(6500, 2700)),
    dict(rgb=(255, 0, 0), hs=(0, 100)),
    dict(rgb=(255, 0, 0), temperature_mired=370),
    dict(hs=(361, 50)), dict(hs=(0, 101)), dict(rgb=(-1, 0, 0)),
])
def test_power_cut_edit_rejects_invalid_values(kwargs):
    from awox import power_cut_scene_with_changes
    with pytest.raises(ValueError):
        power_cut_scene_with_changes(bytes.fromhex('03 32 54 fe'), **kwargs)


@pytest.mark.parametrize('raw', [b'', b'\x11\x32\x72\x01', b'\x05\x32\x72\x01', bytearray(b'\x01\x32\x72\x01'), None])
def test_power_cut_edit_rejects_unsupported_layout(raw):
    from awox import power_cut_scene_with_changes
    with pytest.raises(ValueError):
        power_cut_scene_with_changes(raw, brightness_percent=50)
