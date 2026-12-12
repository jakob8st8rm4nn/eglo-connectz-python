"""Pure codecs for the APK's shared four-byte routine light settings.

The same byte layout is used in the 0x35 schedule and 0x3C presence
responses (g9.j.e -> g9.c.a, APK 1.14.11). Power-cut scene 0x43 has
compatible bytes for the confirmed WHITE (01) and COLOR (03) variants.
This module never sends Bluetooth commands. Unknown flags are preserved.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

from .pir import WIRE_TO_PRESET
from ._numeric import _f32, _integer, _flag, _UNSET, Unset
from .lighting import (MIN_MIREDS, MAX_MIREDS, mired_from_kelvin, _mired_from_percent,
                       percent_from_mired, _kelvin_from_mired, _hs_from_native,
                       _rgb_from_hs, _rgb_to_hsv, hsv_to_native)


def _routine_brightness(value: int | None) -> int:
    # APK i9.r.c: -1 becomes FF; i9.p.c writes the same low byte.
    return 0xFF if value is None else _integer(value, 0, 100, "brightness_percent")


def _temperature_value(
    *, temperature_percent: int | Unset = _UNSET,
    temperature_kelvin: int | Unset = _UNSET,
    temperature_mired: int | Unset = _UNSET,
    temperature_range_kelvin: tuple[int, int] | None = None,
) -> int | None:
    if sum(v is not _UNSET for v in (temperature_percent, temperature_kelvin, temperature_mired)) > 1:
        raise ValueError("supply only one temperature format")
    if temperature_range_kelvin is not None and temperature_percent is _UNSET:
        raise ValueError("temperature_range_kelvin requires temperature_percent")
    if temperature_percent is not _UNSET:
        return _mired_from_percent(
            temperature_percent, temperature_range_kelvin,
            error_message="temperature_percent must be an integer in 0..100",
        )
    if temperature_kelvin is not _UNSET:
        return mired_from_kelvin(temperature_kelvin)
    if temperature_mired is not _UNSET:
        return _integer(temperature_mired, MIN_MIREDS, MAX_MIREDS, "temperature_mired")
    return None


def _routine_hsv_to_native(hue: float, saturation: float) -> tuple[int, int]:
    if not math.isfinite(hue) or not 0 <= hue <= 360:
        raise ValueError("hue must be finite in 0..360 degrees")
    if not math.isfinite(saturation) or not 0 <= saturation <= 1:
        raise ValueError("saturation must be finite in 0..1")
    return (math.floor(_f32(_f32(_f32(hue) * 254.0) / 360.0) + 0.5),
            math.floor(_f32(_f32(saturation) * 254.0) + 0.5))


def _edit_light_fields(raw: bytes, *,
    power_on: bool | Unset = _UNSET,
    brightness_percent: int | None | Unset = _UNSET,
    temperature_kelvin: int | Unset = _UNSET,
    temperature_mired: int | Unset = _UNSET,
    temperature_percent: int | Unset = _UNSET,
    temperature_range_kelvin: tuple[int, int] | None = None,
    rgb: tuple[int, int, int] | Unset = _UNSET,
    hs: tuple[float, float] | Unset = _UNSET,
    candle_enabled: bool | Unset = _UNSET,
    light_fields: bytes | Unset = _UNSET,
    power_cut: bool = False,
) -> bytes:
    """Edit known fields only, using the selected scene or routine codec."""
    if light_fields is not _UNSET:
        if not isinstance(light_fields, (bytes, bytearray)) or len(light_fields) != 4:
            raise ValueError("routine light fields must contain exactly four bytes")
        if any(v is not _UNSET for v in (power_on, brightness_percent, temperature_kelvin,
                temperature_mired, temperature_percent, rgb, hs, candle_enabled)) or temperature_range_kelvin is not None:
            raise ValueError("raw light_fields cannot be combined with light edits")
        return bytes(light_fields)
    temperature = _temperature_value(
        temperature_percent=temperature_percent, temperature_kelvin=temperature_kelvin,
        temperature_mired=temperature_mired, temperature_range_kelvin=temperature_range_kelvin,
    )
    if sum((temperature is not None, rgb is not _UNSET, hs is not _UNSET)) > 1:
        raise ValueError("supply only one color or temperature format")
    data = bytearray(raw)
    if power_on is not _UNSET:
        data[0] = (data[0] & ~1) | _flag(power_on, "power_on")
    if candle_enabled is not _UNSET:
        data[0] = (data[0] & ~16) | (_flag(candle_enabled, "candle_enabled") << 4)
    if brightness_percent is not _UNSET:
        if power_cut and brightness_percent is None:
            raise ValueError("scene brightness must be an integer in 0..100")
        data[1] = _routine_brightness(brightness_percent)
    if temperature is not None:
        data[0] &= ~6
        data[2:4] = temperature.to_bytes(2, "little")
    else:
        color = None
        if rgb is not _UNSET:
            color = _rgb_to_hsv(*rgb)
        elif hs is not _UNSET:
            hue, saturation = hs
            color = (hue, saturation / 100)
        if color is not None:
            data[0] = (data[0] & ~6) | 2
            encoder = hsv_to_native if power_cut else _routine_hsv_to_native
            data[2:4] = bytes(encoder(*color))
    return bytes(data)


def routine_white_settings(
    brightness_percent: int | None,
    temperature_percent: int | Unset = _UNSET,
    *,
    temperature_kelvin: int | Unset = _UNSET,
    temperature_mired: int | Unset = _UNSET,
    temperature_range_kelvin: tuple[int, int] | None = None,
    power_on: bool,
    candle_enabled: bool = False,
) -> bytes:
    """Build four routine bytes as APK i9.r.c/i9.p.c, without I/O.

    Supply exactly one temperature format: Kelvin, mired, or an integer
    percentage (0..100, increasing warmth). Percent uses 153..454 mired
    unless temperature_range_kelvin=(warmest, coldest) is supplied.
    The optional range applies only to percentage input; no model lookup.
    Brightness None encodes the special value FF, not a numeric brightness.
    These are stored routine fields, not immediate commands.
    """
    if all(v is _UNSET for v in (temperature_percent, temperature_kelvin, temperature_mired)):
        raise ValueError("one temperature format is required")
    return _edit_light_fields(bytes(4), power_on=power_on, candle_enabled=candle_enabled,
        brightness_percent=brightness_percent, temperature_percent=temperature_percent,
        temperature_kelvin=temperature_kelvin, temperature_mired=temperature_mired,
        temperature_range_kelvin=temperature_range_kelvin)


def routine_color_settings(
    brightness_percent: int | None,
    red: int,
    green: int,
    blue: int,
    *,
    power_on: bool,
    candle_enabled: bool = False,
) -> bytes:
    """Build APK routine RGB fields, using Math.round rather than truncation.

    Android HSV value is discarded; brightness is supplied separately.
    Brightness None encodes the special value FF, not a numeric brightness.
    """
    return _edit_light_fields(bytes(4), power_on=power_on, candle_enabled=candle_enabled,
                              brightness_percent=brightness_percent, rgb=(red, green, blue))


def routine_hs_settings(
    brightness_percent: int | None, hue_degrees: float, saturation_percent: float,
    *, power_on: bool, candle_enabled: bool = False,
) -> bytes:
    """Build stored HS fields (routine rounding, not immediate truncation)."""
    return _edit_light_fields(bytes(4), power_on=power_on, candle_enabled=candle_enabled,
                              brightness_percent=brightness_percent, hs=(hue_degrees, saturation_percent))


@dataclass(frozen=True)
class LightSettings:
    """Decoded, read-only interpretation; raw_bytes is lossless.

    ``lighting_mode_code`` preserves raw bits 1..2. APK mode decoding
    gives bit 2 (sequence) priority over bit 1 (color). A 0xff brightness, 0xffff temperature,
    or out-of-range values are not reported as valid settings.
    Unused high flag bits are never given invented meanings.
    """

    power_on: bool
    lighting_mode_code: int
    lighting_mode: str | None
    candle_enabled: bool
    brightness_percent: int | None
    temperature_mired: int | None
    hue_native: int | None
    saturation_native: int | None
    sequence_wire_code: int | None
    sequence_preset: int | None
    unknown_flag_bits: int
    raw_bytes: bytes

    @property
    def temperature_kelvin(self) -> int | None:
        return _kelvin_from_mired(self.temperature_mired)

    @property
    def temperature_percent(self) -> int | None:
        """Warmth on the original AwoX scale."""
        return self.get_temperature_percent()

    def get_temperature_percent(
        self, *, temperature_range_kelvin: tuple[int, int] | None = None,
    ) -> int | None:
        """Rounded warmth on the chosen scale; None if no known white value."""
        if self.temperature_mired is None:
            return None
        return percent_from_mired(self.temperature_mired, temperature_range_kelvin=temperature_range_kelvin)

    @property
    def hs(self) -> tuple[float, float] | None:
        if self.hue_native is None or self.saturation_native is None:
            return None
        return _hs_from_native(self.hue_native, self.saturation_native)

    @property
    def rgb(self) -> tuple[int, int, int] | None:
        return _rgb_from_hs(self.hs)


def decode_light_settings(raw: bytes | bytearray) -> LightSettings:
    """Decode exactly four unencrypted light-configuration bytes.

    This is only a response interpretation. It is deliberately not a
    normal-light command or a hardware state claim.
    """
    if not isinstance(raw, (bytes, bytearray)):
        raise TypeError("light settings must be bytes")
    if len(raw) != 4:
        raise ValueError("light settings must have exactly four bytes")
    data = bytes(raw)

    flags, brightness, c2, c3 = data
    code = (flags >> 1) & 0x03
    mode = "sequence" if flags & 0x04 else "color" if flags & 0x02 else "white"
    # APK sequence preset mapping: wire values 1..6 -> UI presets;
    # other wire values map to APK's fallback preset 12.
    sequence_preset = WIRE_TO_PRESET.get(c2, 12) if mode == "sequence" else None
    brightness_percent = brightness if brightness <= 100 else None
    temperature = int.from_bytes(data[2:4], "little")

    return LightSettings(
        power_on=bool(flags & 0x01),
        lighting_mode_code=code,
        lighting_mode=mode,
        candle_enabled=bool(flags & 0x10),
        brightness_percent=brightness_percent,
        temperature_mired=(
            temperature if mode == "white" and MIN_MIREDS <= temperature <= MAX_MIREDS else None
        ),
        hue_native=c2 if mode == "color" and c2 <= 254 else None,
        saturation_native=c3 if mode == "color" and c3 <= 254 else None,
        sequence_wire_code=c2 if mode == "sequence" else None,
        sequence_preset=sequence_preset,
        unknown_flag_bits=flags & ~0x17,
        raw_bytes=data,
    )
