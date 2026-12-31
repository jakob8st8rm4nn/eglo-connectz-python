"""APK PIR settings, packed scenes and separate firmware-derived codecs."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from ._numeric import _f32, percentage_to_value, value_to_percentage

WHITE_MAX = 127
PRESET_TO_WIRE = {1: 1, 4: 2, 2: 3, 6: 4, 3: 5, 5: 6}
WIRE_TO_PRESET = {value: key for key, value in PRESET_TO_WIRE.items()}
from ._numeric import _integer, _byte, _flag, _UNSET, Unset
from .frames import ExtendedCommand, query_frame, addressed_query


@dataclass(frozen=True)
class SceneConfig:
    """f9.e.c/b packed light action; mode 0 white, 1 HSV, 2 sequence.

    Hue/saturation are explicit to avoid assuming Android RGB-to-HSV rounding.
    sequence_fade_duration corresponds to v9.j.c, quantized down to 100 units;
    sequence_color_duration is read from v9.j.d; encode_scene ignores it
    and writes the APK constant 8000 (wire value 80), even after a read.
    No time unit is assumed for these raw duration values.
    """

    mode: int
    brightness: int
    temperature: int = 0
    hue: float = 0.0
    saturation: float = 0.0
    sequence_preset: int = 12
    sequence_fade_duration: int = 0
    sequence_color_duration: int = 8000


def encode_scene(config: SceneConfig, *, schedule: bool = False) -> bytes:
    """f9.e.c; f9.e.d supports the same white/HSV layouts for schedules.

    APK conversion is not a byte-preserving roundtrip of decoded settings.
    """
    _integer(config.mode, 0, 2, "scene mode")
    if config.mode == 0:
        return bytes(
            (
                percentage_to_value(config.brightness, 1, WHITE_MAX),
                percentage_to_value(config.temperature, 0, WHITE_MAX),
                0,
            )
        )
    if config.mode == 1:
        if not 0 <= config.hue < 360 or not math.isfinite(config.hue):
            raise ValueError("hue must be finite in 0..<360 degrees")
        if not 0 <= config.saturation <= 1 or not math.isfinite(config.saturation):
            raise ValueError("saturation must be finite in 0..1")
        hue = int(_f32(config.hue))
        saturation = int(_f32(_f32(config.saturation) * _f32(100.0)))
        return bytes(
            (
                percentage_to_value(config.brightness, 10, 100),
                saturation | ((hue & 1) << 7),
                (hue >> 1) & 255,
            )
        )
    if config.mode == 2 and not schedule:
        if type(config.sequence_preset) is not int:
            raise ValueError("sequence_preset must be an integer")
        _integer(config.sequence_fade_duration, 0, 3199, "sequence_fade_duration")
        steps = config.sequence_fade_duration // 100
        return bytes(
            (
                percentage_to_value(config.brightness, 10, 100),
                PRESET_TO_WIRE.get(config.sequence_preset, 0) | ((steps & 15) << 4),
                ((steps >> 4) & 1) | (80 << 1),
            )
        )
    raise ValueError("supported scene modes are 0/1, plus 2 outside schedules")


def decode_scene(mode: int, data: bytes, *, masked_white: bool = True) -> SceneConfig:
    """f9.e.b (masked white) or f9.e.a (unmasked white).

    An unknown mode retains its mode number with brightness -1, matching the
    APK's partial decode. Other fields in that case are unused placeholders;
    no scene contents are inferred, and encoding unknown modes stays invalid.
    """
    if type(mode) is not int:
        raise ValueError("scene mode must be an integer")
    if len(data) != 3:
        raise ValueError("scene configuration requires three bytes")
    if mode == 0:
        mask = 127 if masked_white else 255
        return SceneConfig(
            0,
            value_to_percentage(data[0] & mask, 1, WHITE_MAX),
            temperature=value_to_percentage(data[1] & mask, 0, WHITE_MAX),
        )
    if mode == 1:
        return SceneConfig(
            1,
            value_to_percentage(data[0], 10, 100),
            hue=(data[1] >> 7) + (data[2] << 1),
            saturation=(data[1] & 127) / 100.0,
        )
    if mode == 2:
        return SceneConfig(
            2,
            value_to_percentage(data[0], 10, 100),
            sequence_preset=WIRE_TO_PRESET.get(data[1] & 15, 12),
            sequence_fade_duration=((data[1] >> 4) + ((data[2] & 1) << 4)) * 100,
            sequence_color_duration=(data[2] >> 1) * 100,
        )
    return SceneConfig(mode, -1)


@dataclass(frozen=True)
class PirSceneFields:
    """Three original scene bytes and their explicitly packed wire fields.

    White/RGB brightness uses the low seven bits and white temperature the
    full byte, as in the examined EPIR-Zm firmware. The original bytes,
    including reserved bits, are retained. The generic APK scene-2 layout
    is decoded without asserting that EPIR-Zm executes it. Unknown or
    inapplicable fields are None; no physical action or capability is inferred.
    Unlike SceneConfig, this view does not round through APK slider values.
    """

    mode: int
    fields: bytes

    def __post_init__(self):
        _integer(self.mode, 0, 3, "scene mode")
        if not isinstance(self.fields, (bytes, bytearray)) or len(self.fields) != 3:
            raise ValueError("PIR scene fields must be exactly three bytes")
        object.__setattr__(self, "fields", bytes(self.fields))

    @property
    def brightness_raw(self) -> int | None:
        if self.mode in (0, 1):
            return self.fields[0] & 0x7F
        if self.mode == 2:
            return self.fields[0]
        return None

    @property
    def temperature_raw(self) -> int | None:
        return self.fields[1] if self.mode == 0 else None

    @property
    def hue_raw(self) -> int | None:
        return ((self.fields[1] >> 7) | (self.fields[2] << 1)) if self.mode == 1 else None

    @property
    def saturation_raw(self) -> int | None:
        return (self.fields[1] & 0x7F) if self.mode == 1 else None

    @property
    def sequence_preset_raw(self) -> int | None:
        return (self.fields[1] & 0x0F) if self.mode == 2 else None

    @property
    def sequence_fade_steps_raw(self) -> int | None:
        return ((self.fields[1] >> 4) | ((self.fields[2] & 1) << 4)) if self.mode == 2 else None

    @property
    def sequence_color_duration_raw(self) -> int | None:
        return (self.fields[2] >> 1) if self.mode == 2 else None


@dataclass(frozen=True)
class PirSettings:
    """PIR configuration fields and original uninterpreted high flag bits.

    encode() and decode() operate on bytes without device communication.
    raw_settings preserves the nine bytes of a decoded readback, or is None
    for a newly constructed or edited instance. It does not affect equality.
    """
    nightlight: SceneConfig
    motion: SceneConfig
    sensitivity: int
    timeout: int
    motion_enabled: bool
    nightlight_enabled: bool
    luminosity_threshold: int
    reserved_flags_raw: int = 0  # C8 high bits 5..7, unclassified in APK
    raw_settings: bytes | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def nightlight_wire(self) -> PirSceneFields | None:
        """Original packed nightlight scene, only on decoded readbacks."""
        if self.raw_settings is None:
            return None
        return PirSceneFields(self.raw_settings[0] & 3, self.raw_settings[2:5])

    @property
    def motion_wire(self) -> PirSceneFields | None:
        """Original packed motion scene, only on decoded readbacks."""
        if self.raw_settings is None:
            return None
        return PirSceneFields((self.raw_settings[0] >> 2) & 3, self.raw_settings[5:8])

    def encode(self) -> bytes:
        """Encode as the APK does; not a lossless backup/restore operation."""
        if (
            type(self.motion_enabled) is not bool
            or type(self.nightlight_enabled) is not bool
        ):
            raise TypeError("motion_enabled and nightlight_enabled must be bool")
        if not isinstance(self.nightlight, SceneConfig) or not isinstance(
            self.motion, SceneConfig
        ):
            raise TypeError("nightlight and motion must be SceneConfig")
        _integer(self.nightlight.mode, 0, 2, "nightlight mode")
        _integer(self.motion.mode, 0, 2, "motion mode")
        _integer(self.sensitivity, 0, 15, "sensitivity")
        _byte(self.timeout, "timeout")
        _integer(self.luminosity_threshold, 0, 7, "luminosity threshold")
        if type(self.reserved_flags_raw) is not int or self.reserved_flags_raw & ~0xE0:
            raise ValueError("reserved PIR C8 flags must only use bits 5..7")
        return (
            bytes(
                (
                    self.nightlight.mode
                    | (self.motion.mode << 2)
                    | (self.sensitivity << 4),
                    self.timeout,
                )
            )
            + encode_scene(self.nightlight)
            + encode_scene(self.motion)
            + bytes(
                (
                    int(self.motion_enabled)
                    | (int(self.nightlight_enabled) << 1)
                    | (self.luminosity_threshold << 2)
                    | self.reserved_flags_raw,
                )
            )
        )

    def matches(self, readback: PirSettings | None) -> bool:
        """Compare encoded write settings against the original nine read bytes.

        Do not re-encode the readback: decoding can lose information. A missing
        or unencodable configuration does not match. No I/O is performed;
        callers must verify read success and device association separately.
        """
        if not isinstance(readback, PirSettings) or readback.raw_settings is None:
            return False
        try:
            return self.encode() == readback.raw_settings
        except (ValueError, TypeError):
            return False

    @classmethod
    def decode(cls, data: bytes) -> "PirSettings":
        """Decode the PIR settings payload into a PirSettings instance."""
        if len(data) != 9:
            raise ValueError("PIR settings require nine bytes")
        settings = cls(
            decode_scene(data[0] & 3, data[2:5]),
            decode_scene((data[0] >> 2) & 3, data[5:8]),
            data[0] >> 4,
            data[1],
            bool(data[8] & 1),
            bool(data[8] & 2),
            (data[8] >> 2) & 7,
            data[8] & 0xE0,
        )
        object.__setattr__(settings, "raw_settings", bytes(data))
        return settings



def pir_scene_with_changes(
    mode: int, scene_fields: bytes, *,
    brightness_raw: int | Unset = _UNSET,
    temperature_raw: int | Unset = _UNSET,
    hue_raw: int | Unset = _UNSET,
    saturation_raw: int | Unset = _UNSET,
    sequence_preset_raw: int | Unset = _UNSET,
    sequence_fade_steps_raw: int | Unset = _UNSET,
    sequence_color_duration_raw: int | Unset = _UNSET,
) -> bytes:
    """Edit explicit fields in an existing three-byte wire scene.

    No rounding through the decoded APK slider values and no device I/O.
    White/RGB brightness uses the low seven bits per EPIR-Zm firmware;
    white temperature is the full byte (read by the firmware without a mask).
    RGB hue occupies nine bits, saturation seven. Sequence field widths come
    from the generic APK codec, not proof of execution on EPIR-Zm.
    Unknown modes can be retained unchanged or supplied as opaque bytes.
    """
    raw = bytearray(PirSceneFields(mode, scene_fields).fields)
    if brightness_raw is not _UNSET:
        if mode in (0, 1):
            raw[0] = (raw[0] & 0x80) | _integer(brightness_raw, 0, 127, "brightness_raw")
        elif mode == 2:
            raw[0] = _byte(brightness_raw, "brightness_raw")
        else:
            raise ValueError("unknown PIR brightness field layout")
    if temperature_raw is not _UNSET:
        if mode != 0:
            raise ValueError("temperature is a white scene field")
        raw[1] = _byte(temperature_raw, "temperature_raw")
    if hue_raw is not _UNSET:
        if mode != 1:
            raise ValueError("hue is an RGB scene field")
        hue = _integer(hue_raw, 0, 511, "hue_raw")
        raw[1] = (raw[1] & 0x7F) | ((hue & 1) << 7)
        raw[2] = hue >> 1
    if saturation_raw is not _UNSET:
        if mode != 1:
            raise ValueError("saturation is an RGB scene field")
        raw[1] = (raw[1] & 0x80) | _integer(saturation_raw, 0, 127, "saturation_raw")
    if any(v is not _UNSET for v in (
        sequence_preset_raw, sequence_fade_steps_raw, sequence_color_duration_raw,
    )):
        if mode != 2:
            raise ValueError("sequence fields require sequence mode")
        if sequence_preset_raw is not _UNSET:
            raw[1] = (raw[1] & 0xF0) | _integer(sequence_preset_raw, 0, 15, "sequence_preset_raw")
        if sequence_fade_steps_raw is not _UNSET:
            fade = _integer(sequence_fade_steps_raw, 0, 31, "sequence_fade_steps_raw")
            raw[1] = (raw[1] & 0x0F) | ((fade & 15) << 4)
            raw[2] = (raw[2] & 0xFE) | (fade >> 4)
        if sequence_color_duration_raw is not _UNSET:
            raw[2] = (raw[2] & 1) | (_integer(
                sequence_color_duration_raw, 0, 127, "sequence_color_duration_raw"
            ) << 1)
    return bytes(raw)


@dataclass(frozen=True)
class PirWritePart:
    """Byte-exact nine-byte PIR settings for opcode 0x11.

    Like ScheduleWritePart and PresenceWritePart, a pure wire value.
    Supports a pure byte-exact readback comparison; no baseline check,
    command sequencing or I/O.
    All omitted fields (including unclassified bits/modes) remain unchanged.
    """

    settings: bytes

    def __post_init__(self):
        if not isinstance(self.settings, (bytes, bytearray)) or len(self.settings) != 9:
            raise ValueError("PIR settings must be exactly nine bytes")
        object.__setattr__(self, "settings", bytes(self.settings))

    @classmethod
    def from_read(cls, reading: PirSettings) -> PirWritePart:
        """Copy the original bytes without re-encoding decoded scenes."""
        if not isinstance(reading, PirSettings) or reading.raw_settings is None:
            raise ValueError("original PIR settings readback required")
        return cls(reading.raw_settings)

    def matches(self, readback: PirSettings | None) -> bool:
        """Compare all nine pending write bytes with the original read bytes.

        No normalization, masks, timing tolerance or I/O. Missing or edited
        readbacks without original bytes do not match. The caller must
        ensure a successful read from the intended device; equality alone
        does not prove that a write caused the state or persisted in flash.
        """
        return (
            isinstance(readback, PirSettings)
            and readback.raw_settings is not None
            and self.settings == readback.raw_settings
        )

    @property
    def nightlight_fields(self) -> bytes:
        return self.settings[2:5]

    @property
    def motion_fields(self) -> bytes:
        return self.settings[5:8]

    @property
    def nightlight_wire(self) -> PirSceneFields:
        """Packed scene with explicit raw field decoding."""
        return PirSceneFields(self.settings[0] & 3, self.nightlight_fields)

    @property
    def motion_wire(self) -> PirSceneFields:
        """Packed scene with explicit raw field decoding."""
        return PirSceneFields((self.settings[0] >> 2) & 3, self.motion_fields)

    def with_changes(
        self, *,
        sensitivity: int | Unset = _UNSET,
        timeout: int | Unset = _UNSET,
        motion_enabled: bool | Unset = _UNSET,
        nightlight_enabled: bool | Unset = _UNSET,
        luminosity_threshold: int | Unset = _UNSET,
        nightlight: SceneConfig | Unset = _UNSET,
        motion: SceneConfig | Unset = _UNSET,
        nightlight_mode: int | Unset = _UNSET,
        motion_mode: int | Unset = _UNSET,
        nightlight_fields: bytes | Unset = _UNSET,
        motion_fields: bytes | Unset = _UNSET,
    ) -> PirWritePart:
        """Encode only explicitly supplied fields; timeout is the raw byte.

        A SceneConfig replaces that entire scene using the original APK
        encoder. For lossless field edits pass raw scene fields (optionally
        edited by pir_scene_with_changes). Raw mode requires matching raw
        fields; a caller changing a scene mode supplies its new layout.
        Mode code 3 and arbitrary raw scene bytes are representable, not
        an assertion that the firmware executes them.
        """
        raw = bytearray(self.settings)
        if sensitivity is not _UNSET:
            raw[0] = (raw[0] & 0x0F) | (_integer(sensitivity, 0, 15, "sensitivity") << 4)
        if timeout is not _UNSET:
            raw[1] = _byte(timeout, "timeout")
        if motion_enabled is not _UNSET:
            raw[8] = (raw[8] & ~1) | _flag(motion_enabled, "motion_enabled")
        if nightlight_enabled is not _UNSET:
            raw[8] = (raw[8] & ~2) | (_flag(nightlight_enabled, "nightlight_enabled") << 1)
        if luminosity_threshold is not _UNSET:
            raw[8] = (raw[8] & ~0x1C) | (_integer(luminosity_threshold, 0, 7, "luminosity_threshold") << 2)
        for scene, mode, fields, shift, start in (
            (nightlight, nightlight_mode, nightlight_fields, 0, 2),
            (motion, motion_mode, motion_fields, 2, 5),
        ):
            if scene is not _UNSET:
                if mode is not _UNSET or fields is not _UNSET:
                    raise ValueError("supply either a scene configuration or raw scene fields")
                if not isinstance(scene, SceneConfig):
                    raise TypeError("scene must be SceneConfig")
                fields = encode_scene(scene)
                mode = scene.mode
            if mode is not _UNSET:
                if fields is _UNSET:
                    raise ValueError("raw mode requires three raw scene bytes")
                raw[0] = (raw[0] & ~(3 << shift)) | (_integer(mode, 0, 3, "scene mode") << shift)
            if fields is not _UNSET:
                if not isinstance(fields, (bytes, bytearray)) or len(fields) != 3:
                    raise ValueError("PIR scene fields must be exactly three bytes")
                raw[start:start + 3] = fields
        return PirWritePart(bytes(raw))


# APK 1.14.12 and EPIR-Zm HW 4.64 / FW 3.0.2_1610 static findings.
# These conversions do not select or verify the connected device's firmware.
PIR_TIMEOUT_STEP_SECONDS = 10
PIR_TIMEOUT_MAX_SECONDS = 255 * PIR_TIMEOUT_STEP_SECONDS
_EPIR_ZM_ILLUMINANCE_ZCL = (3011, 10001, 13980, 16022, 18752, 30001)


def pir_timeout_seconds(raw: int) -> int | None:
    """Nominal duration of the local timer; raw zero has unresolved semantics."""
    _byte(raw, "PIR timeout")
    return raw * PIR_TIMEOUT_STEP_SECONDS if raw else None


def pir_timeout_raw(seconds: int) -> int:
    """Encode regular seconds exactly; use the raw codec for special values."""
    _integer(seconds, PIR_TIMEOUT_STEP_SECONDS, PIR_TIMEOUT_MAX_SECONDS, "PIR duration seconds")
    if seconds % PIR_TIMEOUT_STEP_SECONDS:
        raise ValueError("PIR duration must be in 10-second steps")
    return seconds // PIR_TIMEOUT_STEP_SECONDS


def epir_zm_temperature_mired(raw: int) -> int:
    """Reconstructed nominal emitted ZCL mired value for raw 0..127."""
    _integer(raw, 0, WHITE_MAX, "PIR white temperature raw")
    # 607 - trunc((raw - 127) * (-301/127) + 153 + .5)
    return 607 - ((2 * 454 * 127 - 2 * 301 * raw + 127) // (2 * 127))


def epir_zm_temperature_raw(mired: int) -> int:
    """Nearest regular firmware temperature code (0..127), no clamping."""
    _integer(mired, 153, 454, "PIR white temperature mired")
    return min(range(WHITE_MAX + 1),
               key=lambda raw: (abs(epir_zm_temperature_mired(raw) - mired), raw))


def epir_zm_brightness_percent(mode: int, raw: int) -> float | None:
    """Nominal firmware level of a regular white/RGB brightness byte.

    The firmware masks its high bit. Return None outside regular
    APK-encoded ranges; the original byte remains available separately.
    This is not a measured lamp state.
    """
    _integer(mode, 0, 3, "scene mode")
    value = _byte(raw, "brightness_raw") & 127
    if mode == 0 and 1 <= value <= WHITE_MAX:
        return value * 100 / WHITE_MAX
    if mode == 1 and 10 <= value <= 100:
        return float(value)
    return None


def epir_zm_brightness_raw(mode: int, percent: int) -> int:
    """Encode nominal EPIR-Zm regular level; not the APK slider coordinate.

    The raw scene codec also represents codes outside these regular scales.
    """
    _integer(mode, 0, 1, "white/RGB mode")
    _integer(percent, 1 if mode == 0 else 10, 100, "brightness percent")
    return max(1, (percent * WHITE_MAX + 50) // 100) if mode == 0 else percent


def epir_zm_illuminance_zcl(raw: int) -> int:
    """Exact static firmware ZCL illuminance table, 0xFFFF for other codes.

    Exposes the encoded MeasuredValue, not lux, calibration or sensor
    accuracy. Units/display and treatment of special values are caller-owned.
    """
    _byte(raw, "PIR luminosity")
    return _EPIR_ZM_ILLUMINANCE_ZCL[raw - 1] if 1 <= raw <= 6 else 0xFFFF


def pir_settings_get(destination: int) -> ExtendedCommand:
    """APK i9.l: 12 + destination LE16; no settings are changed."""
    return addressed_query(destination, 0x12)


def pir_settings_set(settings: PirSettings | PirWritePart) -> ExtendedCommand:
    """APK i9.m: one unaddressed 11 + nine PIR configuration bytes.

    There is no target address in this command. Never imply a specific
    receiver or automatic success acknowledgement from the wire layout.
    """
    if isinstance(settings, PirWritePart):
        data = settings.settings
    elif isinstance(settings, PirSettings):
        data = settings.encode()
    else:
        raise TypeError("settings must be PirSettings or PirWritePart")
    return ExtendedCommand(query_frame(b"\x11" + data))


def pir_luminosity_get(destination: int) -> ExtendedCommand:
    """APK i9.k: 13 + destination LE16; reply is a raw byte, not lux."""
    return addressed_query(destination, 0x13)


def pir_target_group_get() -> ExtendedCommand:
    """Firmware-derived local 0x10 query candidate; not hardware validated."""
    return ExtendedCommand(query_frame(b"\x10"))


def pir_target_group_set(group_address: int) -> ExtendedCommand:
    """Firmware-derived local 0x0F + group LE16 candidate.

    No destination field. The protocol accepts a uint16 field; this encoder
    does not allocate addresses or assign special/broadcast semantics.
    """
    _integer(group_address, 0, 65535, "group address")
    return ExtendedCommand(query_frame(b"\x0f" + group_address.to_bytes(2, "little")))


def parse_pir_target_group(decrypted_response: bytes) -> int:
    """Candidate 0x10 response: opcode followed by group LE16.

    Preserve any raw 16-bit group value. No sender ID or transaction token.
    """
    if not isinstance(decrypted_response, (bytes, bytearray)):
        raise TypeError("PIR group response must be bytes")
    if len(decrypted_response) < 3 or decrypted_response[0] != 0x10:
        raise ValueError("expected 0x10 group response with two group bytes")
    return int.from_bytes(decrypted_response[1:3], "little")
