"""APK 1.14.10/1.14.11 mesh schedule configuration and replies.

Read-only queries/responses use 0x35; configuration writes/replies use
0x33, as documented by j9.e/i9.e, j9.r/i9.r and h9.i/g9.j. Read operations do not enable automations. A write response and a stored
readback describe different protocol operations.
"""

from __future__ import annotations

from dataclasses import dataclass

from .light_settings import LightSettings, decode_light_settings, _edit_light_fields
from ._numeric import _UNSET, Unset, _flag, _edit_weekdays, _integer

SCHEDULE_PAIRS = {"nightlight": (5, 6), "dawn_simulator": (7, 8)}
SCHEDULE_SINGLE_READS = {"timer": 2, "program": 3}  # Default single-part routines


def _normalize_timer_time_byte(value: int) -> int:
    """Clear the two timer time-mode bits, preserving the other six bits."""
    return value & 0xFC


def schedule_routine_ids(property_name: str, *, slot: int = 1) -> tuple[int, ...]:
    """Return the native IDs of an individual or paired schedule, in wire order.

    The program slot selects routine 3 or 4. Other schedules have fixed
    IDs and do not use the slot argument. No device I/O is performed.
    """
    if property_name == "program":
        if type(slot) is not int or slot not in (1, 2):
            raise ValueError("program slot must be 1 or 2")
        return (SCHEDULE_SINGLE_READS["program"] + slot - 1,)
    if isinstance(property_name, str):
        if property_name in SCHEDULE_SINGLE_READS:
            return (SCHEDULE_SINGLE_READS[property_name],)
        if property_name in SCHEDULE_PAIRS:
            return SCHEDULE_PAIRS[property_name]
    raise ValueError("unknown schedule property")


def schedule_end_weekdays_mask(
    weekdays_mask: int,
    start_time: tuple[int, int],
    end_time: tuple[int, int],
) -> int:
    """Return the end routine's weekdays for a finite clock-time window.

    Bits 0..6 represent Sunday..Saturday. An end earlier than the start
    belongs to the next calendar day. Equal times are not shifted. This helper
    does not determine execution order. The repeat bit is not part of the
    mask. For never-off, disable the end routine instead of using this helper.
    No schedule bytes are changed and no device I/O is performed.
    """
    _integer(weekdays_mask, 0, 0x7F, "weekdays_mask")
    for name, value in (("start_time", start_time), ("end_time", end_time)):
        if not isinstance(value, tuple) or len(value) != 2:
            raise ValueError(f"{name} must be an (hour, minute) tuple")
        _integer(value[0], 0, 23, f"{name} hour")
        _integer(value[1], 0, 59, f"{name} minute")
    if end_time < start_time:
        return ((weekdays_mask << 1) & 0x7F) | (weekdays_mask >> 6)
    return weekdays_mask


@dataclass(frozen=True)
class SchedulePart:
    """One decoded schedule routine, including its device error status if present."""
    mesh_id: int
    routine_id: int
    enabled: bool | None
    error_code: int | None
    time_mode: int | None
    minutes: int | None
    hour: int | None
    minute: int | None
    repeat: bool | None
    weekdays_mask: int | None
    transition_minutes: int | None
    light_fields: bytes | None
    current_part: int | None
    total_part: int | None
    raw_response: bytes

    @property
    def remaining_minutes(self) -> int | None:
        """Device-reported timer duration/remainder, even when disabled.

        Check enabled separately; the value does not prove a running
        countdown or reveal its originally configured duration. None for
        other routines or errors.
        """
        return self.minutes if self.valid and self.routine_id == 2 and self.time_mode == 0 else None

    @property
    def clock_time(self) -> tuple[int, int] | None:
        """Decoded (hour, minute) in clock mode 1, or None for other modes,
        invalid replies, out-of-range values and the never-off marker.
        """
        if (self.valid and self.time_mode == 1
                and self.hour is not None and 0 <= self.hour < 24
                and self.minute is not None and 0 <= self.minute < 60):
            return self.hour, self.minute
        return None

    @property
    def never_off(self) -> bool | None:
        """Recognize the disabled 31:63 marker on end routines 6 and 8."""
        if not self.valid or self.routine_id not in (6, 8):
            return None
        return self.is_clock_sentinel and self.enabled is False

    @property
    def valid(self) -> bool:
        """Whether this decoded schedule part has the valid status flag."""
        return self.error_code is None

    @property
    def light_settings(self) -> LightSettings | None:
        """APK-decoded light fields, or None for a device error reply."""
        return (
            decode_light_settings(self.light_fields)
            if self.light_fields is not None
            else None
        )

    @property
    def is_clock_sentinel(self) -> bool:
        """True only for the APK-recognized time_mode=1, 31:63 marker.

        Never-off uses this marker together with a disabled end routine.
        This property checks the time marker only.
        """
        return self.time_mode == 1 and self.hour == 31 and self.minute == 63

    @property
    def clock_extra_flag(self) -> bool | None:
        """Raw clock-hour bit 6; no assigned public function."""
        if self.time_mode in (None, 0):
            return None
        return bool(self.raw_response[5] & 0x40)


@dataclass(frozen=True)
class ScheduleRead:
    """An addressed schedule read. Timer (2) and program (3/4) are single-part; 5/6 and 7/8 are pairs.

    For a pair, end=None means missing response, not firmware confirmation
    that the end routine does not exist. For program routines 3/4, complete
    means ONE addressed valid reply, not proof of all program slots.
    """

    mesh_id: int
    property_name: str
    start: SchedulePart
    end: SchedulePart | None
    slot: int = 1

    @property
    def complete(self) -> bool:
        """Whether the expected schedule part or pair was fully received."""
        if self.property_name not in SCHEDULE_SINGLE_READS and self.property_name not in SCHEDULE_PAIRS:
            return False
        routine_ids = schedule_routine_ids(self.property_name, slot=self.slot)
        parts = (self.start,) if self.end is None else (self.start, self.end)
        return len(parts) == len(routine_ids) and all(
            part.valid and part.mesh_id == self.mesh_id and part.routine_id == routine_id
            for part, routine_id in zip(parts, routine_ids)
        )

    @property
    def remaining_minutes(self) -> int | None:
        """Reported timer value from a complete read; check start.enabled separately."""
        return self.start.remaining_minutes if self.complete and self.property_name == "timer" else None

    @property
    def never_off(self) -> bool | None:
        if not self.complete or self.property_name not in SCHEDULE_PAIRS or self.end is None:
            return None
        return self.end.never_off

    def write_parts_with_enabled(self, enabled: bool) -> tuple[ScheduleWritePart, ...]:
        """Build changes from a complete read, keeping never-off ends disabled.

        No I/O, no automatic weekday shift, and no fabricated end time.
        An end with the 31:63 marker is never enabled by this helper.
        """
        _flag(enabled, "enabled")
        if not self.complete:
            raise ValueError("a complete schedule read is required")
        start = ScheduleWritePart.from_read(self.start).with_changes(enabled=enabled)
        if self.end is None:
            return (start,)
        end = ScheduleWritePart.from_read(self.end).with_changes(
            enabled=enabled and not self.end.is_clock_sentinel)
        return (start, end)


def parse_schedule_read(decrypted_response: bytes) -> SchedulePart:
    """Decode only fields established in g9.j.e's 0x35 receiver.

    Error reply: 35 addrLE FF errorCode routineId. The APK logs this
    instead of returning a positive schedule. Preserve the code as-is.
    Normal reply: 35 addrLE routine/enabled, followed by bytes 4..12
    for time/day/fade/light and current/total. Trailer is retained.
    """
    if not isinstance(decrypted_response, (bytes, bytearray)):
        raise TypeError("schedule reply must be bytes")
    if len(decrypted_response) < 6 or decrypted_response[0] != 0x35:
        raise ValueError("expected decrypted 0x35 schedule response")
    if decrypted_response[3] == 0xFF:
        if decrypted_response[5] not in (2, 3, 4, 5, 6, 7, 8):
            raise ValueError("unexpected schedule-error routine ID")
    else:
        if len(decrypted_response) < 13:
            raise ValueError("valid schedule reply needs at least 13 bytes")
        if decrypted_response[3] & 0x7F not in (2, 3, 4, 5, 6, 7, 8):
            raise ValueError("unexpected schedule routine ID")
    raw = bytes(decrypted_response)
    if len(raw) < 6 or raw[0] != 0x35:
        raise ValueError("expected decrypted 0x35 schedule response")
    mesh_id = int.from_bytes(raw[1:3], "little")
    if raw[3] == 0xFF:
        routine = raw[5]
        if routine not in (2, 3, 4, 5, 6, 7, 8):
            raise ValueError("unexpected schedule-error routine ID")
        return SchedulePart(
            mesh_id,
            routine,
            None,
            raw[4],
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            raw,
        )
    if len(raw) < 13:
        raise ValueError("valid schedule reply needs at least 13 bytes")
    routine = raw[3] & 0x7F
    if routine not in (2, 3, 4, 5, 6, 7, 8):
        raise ValueError("unexpected schedule routine ID")
    # APK g9.j.e forces routine 2 (timer) to relative duration mode.
    mode = 0 if routine == 2 else raw[4] & 3
    # APK: time mode 0 carries a 12-bit duration; for others hour/minute.
    duration = (((raw[4] >> 4) & 0xF) << 8 | raw[5]) if mode == 0 else None
    hour = (raw[5] & 31) if mode != 0 else None
    minute = (raw[4] >> 2) if mode != 0 else None
    return SchedulePart(
        mesh_id,
        routine,
        bool(raw[3] & 0x80),
        None,
        mode,
        duration,
        hour,
        minute,
        bool(raw[6] & 0x80),
        raw[6] & 0x7F,
        raw[7] & 0x3F,
        raw[8:12],
        raw[12] & 0x0F,
        (raw[12] >> 4) & 0x0F,
        raw,
    )


@dataclass(frozen=True)
class ScheduleWritePart:
    """Byte-exact 10-byte schedule settings used in APK i9.r.c (type 0x33).

    This is deliberately a transparent protocol value, not a background
    scheduler. timer/clock build new settings; from_read preserves unknown
    flags/light encodings when editing an existing record. No BLE I/O.
    """

    settings: bytes

    def __post_init__(self):
        if (
            not isinstance(self.settings, (bytes, bytearray))
            or len(self.settings) != 10
        ):
            raise ValueError("schedule settings must contain precisely ten bytes")
        settings = bytes(self.settings)
        if len(settings) != 10:
            raise ValueError("schedule settings must contain precisely ten bytes")
        object.__setattr__(self, "settings", settings)
        if self.routine_id not in (2, 3, 4, 5, 6, 7, 8):
            raise ValueError("supported schedule routine IDs are 2, 3, 4, 5, 6, 7, 8")

    @classmethod
    def from_read(cls, part: SchedulePart) -> "ScheduleWritePart":
        """Copy the ten original schedule setting bytes from a valid read response."""
        if not isinstance(part, SchedulePart) or not part.valid:
            raise ValueError("a valid device schedule response is required")
        raw = part.raw_response
        if len(raw) < 13 or raw[0] != 0x35:
            raise ValueError("invalid original schedule response")
        if int.from_bytes(raw[1:3], "little") != part.mesh_id or (raw[3] & 0x7F) != part.routine_id:
            raise ValueError("original schedule response does not match device or routine")
        return cls(raw[3:13])

    @classmethod
    def timer(
        cls, minutes: int, light_fields: bytes, *, enabled: bool,
        transition_minutes: int = 0
    ) -> "ScheduleWritePart":
        """Create relative timer routine 2; no implicit device read or write.

        Unspecified fields start at zero, as in the APK encoder's buffer.
        Use from_read when editing a device's existing settings instead.
        """
        return cls(b"\x02" + bytes(9)).with_changes(
            duration_minutes=minutes, light_fields=light_fields, transition_minutes=transition_minutes,
            enabled=enabled
        )

    @classmethod
    def clock(
        cls,
        routine_id: int,
        hour: int,
        minute: int,
        light_fields: bytes,
        *,
        enabled: bool,
        weekdays_mask: int = 0,
        repeat: bool = False,
        transition_minutes: int = 0,
    ) -> "ScheduleWritePart":
        """Create clock mode 1 for program (3/4), nightlight (5/6), dawn (7/8).

        Sunday is weekday bit 0. Other raw time modes/flags are retained by
        from_read; this builder does not assign them unproven meanings.
        Paired writes set their part markers in the existing send path.
        """
        if type(routine_id) is not int or routine_id not in (3, 4, 5, 6, 7, 8):
            raise ValueError("clock routine ID must be 3, 4, 5, 6, 7 or 8")
        return cls(bytes((routine_id, 1)) + bytes(8)).with_changes(
            clock_time=(hour, minute), weekdays_mask=weekdays_mask, repeat=repeat,
            light_fields=light_fields, transition_minutes=transition_minutes,
            enabled=enabled,
        )

    @property
    def routine_id(self) -> int:
        return self.settings[0] & 0x7F

    @property
    def enabled(self) -> bool:
        return bool(self.settings[0] & 0x80)

    @property
    def configuration_bytes(self) -> bytes:
        """Original settings without the final transfer-counter byte.

        Includes the timer duration/remainder and all unknown setting bits.
        This is not a normalized comparison or write-readback tolerance.
        """
        return self.settings[:-1]

    def matches(self, readback: SchedulePart | ScheduleRead | None) -> bool:
        """Compare this part with an immediate configuration readback, without I/O.

        A ScheduleRead must be complete; select its matching routine ID.
        Compare both write parts separately for a paired configuration. The
        caller must ensure the read belongs to the intended device.

        Ignore transfer counters and accept clearing clock-hour bit 6 in
        clock-mode programs 3/4. An enabled timer accepts the submitted
        duration or one minute less, with a minimum reported value of one.
        It also accepts the firmware rounding of an exact multiple of 256
        up by one minute. Disabled timers require the exact duration.
        Other stored bytes must match. This does not evaluate the write ACK
        or prove that a write caused the observed state.
        """
        try:
            if isinstance(readback, ScheduleRead):
                if not readback.complete:
                    return False
                readback = (readback.start if readback.start.routine_id == self.routine_id
                            else readback.end)
            if not isinstance(readback, SchedulePart) or not readback.valid:
                return False
            actual = ScheduleWritePart.from_read(readback).configuration_bytes
        except (ValueError, TypeError):
            return False
        expected = self.configuration_bytes
        # All configuration bytes other than the two time bytes must match.
        if actual[0] != expected[0] or actual[3:] != expected[3:]:
            return False
        if self.routine_id == 2:
            # Compare against the same relative-time encoding as schedule_set.
            if (actual[1] & 0x0F) != (_normalize_timer_time_byte(expected[1]) & 0x0F):
                return False
            duration = ((expected[1] & 0xF0) << 4) | expected[2]
            remaining = ((actual[1] & 0xF0) << 4) | actual[2]
            if not (1 <= duration <= 1439 and remaining >= 1):
                return False
            if remaining == duration:
                return True
            return self.enabled and (
                remaining == duration - 1
                # A zero low byte is sent as 1. Normalizing duration - 1
                # this way would only produce the already accepted duration.
                or (duration % 256 == 0 and remaining == duration + 1)
            )
        if actual[1] != expected[1]:
            return False
        return actual[2] == expected[2] or (
            self.routine_id in (3, 4) and (expected[1] & 3) == 1
            and actual[2] == (expected[2] & 0xBF)
        )

    def with_changes(self, *,
        enabled: bool | Unset = _UNSET,
        weekdays_mask: int | Unset = _UNSET,
        repeat: bool | Unset = _UNSET,
        clock_time: tuple[int, int] | Unset = _UNSET,
        duration_minutes: int | Unset = _UNSET,
        transition_minutes: int | Unset = _UNSET,
        never_off: bool | Unset = _UNSET,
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
    ) -> ScheduleWritePart:
        """Return a new part, no I/O.

        never_off=True is an explicit end-routine edit: set the 31:63
        marker and clear enabled. To leave that mode, supply a valid
        clock_time; enabling an end with the marker requires a valid time.
        Other fields are preserved, including raw markers on unrelated edits.
        No weekday shift or automatic simulated dimming is performed.
        """
        raw = bytearray(self.settings)
        enabled_bit = None if enabled is _UNSET else _flag(enabled, "enabled")
        is_end_marker = self.routine_id in (6, 8) and raw[1] == ((63 << 2) | 1) and (raw[2] & 31) == 31
        if never_off is not _UNSET:
            _flag(never_off, "never_off")
            if self.routine_id not in (6, 8):
                raise ValueError("never_off is only defined for end routines 6 and 8")
            if never_off:
                if clock_time is not _UNSET or duration_minutes is not _UNSET or enabled_bit == 1:
                    raise ValueError("never_off conflicts with a time or enabled=True")
                raw[1] = (63 << 2) | 1
                raw[2] = (raw[2] & 0xE0) | 31
                enabled_bit = 0
            elif clock_time is _UNSET and is_end_marker:
                raise ValueError("disabling never_off requires an explicit clock_time")
        if enabled_bit is not None:
            if enabled_bit and is_end_marker and clock_time is _UNSET:
                raise ValueError("enabling a never-off end requires an explicit clock_time")
            raw[0] = (raw[0] & 127) | (enabled_bit << 7)
        if clock_time is not _UNSET:
            if duration_minutes is not _UNSET or self.routine_id == 2 or (raw[1] & 3) == 0:
                raise ValueError("clock time requires a clock routine")
            hour, minute = clock_time
            _integer(hour, 0, 23, "hour")
            _integer(minute, 0, 59, "minute")
            raw[1] = (raw[1] & 3) | (minute << 2)
            raw[2] = (raw[2] & 0xE0) | hour
        if duration_minutes is not _UNSET:
            if self.routine_id != 2:
                raise ValueError("relative timer routine 2 required")
            _integer(duration_minutes, 1, 1439, "timer duration")
            raw[1] = (raw[1] & 0x0C) | ((duration_minutes >> 8) << 4)
            raw[2] = duration_minutes & 255
        raw[3] = _edit_weekdays(raw[3], weekdays_mask, repeat)
        if transition_minutes is not _UNSET:
            raw[4] = (raw[4] & 0xC0) | _integer(transition_minutes, 0, 63, "transition_minutes")
        raw[5:9] = _edit_light_fields(self.settings[5:9],
            power_on=power_on, brightness_percent=brightness_percent,
            temperature_kelvin=temperature_kelvin, temperature_mired=temperature_mired,
            temperature_percent=temperature_percent, temperature_range_kelvin=temperature_range_kelvin,
            rgb=rgb, hs=hs, candle_enabled=candle_enabled, light_fields=light_fields,
        )
        return ScheduleWritePart(bytes(raw))


@dataclass(frozen=True)
class ScheduleSetResponse:
    """A 0x33 reply, not proof of persistent execution or saved schedule.

    Code 0x99 is the APK's follow-up trigger for start routines 5 and 7.
    Only 0x00 is the documented success callback; other device codes are
    preserved unchanged. The decoder exposes ACK byte 4 as ``action``.
    The action byte can differ from the response opcode.
    """

    mesh_id: int
    status_code: int
    action: int
    routine_id: int
    raw_response: bytes

    @property
    def success(self) -> bool:
        """True only for a decoded successful 0x33 status."""
        return self.status_code == 0

    @property
    def requires_followup(self) -> bool:
        """Whether the 0x33 result requests the second part of a pair."""
        return self.status_code == 0x99 and self.routine_id in (5, 7)


@dataclass(frozen=True)
class ScheduleWriteResult:
    """A completed local write attempt; missing ACK leaves outcome UNKNOWN.

    For timer routine 2 and program routines 3/4, complete means a positive
    0x00 device ACK to their single packet. For paired routines, complete is strictly an observed
    final response code 0 for routine 6/8 after the 0x99 continuation.
    Neither case proves saved settings or actual execution. No implicit readback, retry or rollback is performed.
    """

    mesh_id: int
    property_name: str
    start_response: ScheduleSetResponse | None
    end_response: ScheduleSetResponse | None
    end_sent: bool
    slot: int = 1

    @property
    def complete(self) -> bool:
        """Whether the requested write or pair has a complete response result."""
        if self.property_name in ("timer", "program"):
            expected_routine, = schedule_routine_ids(self.property_name, slot=self.slot)
            return bool(
                not self.end_sent
                and self.end_response is None
                and self.start_response is not None
                and self.start_response.mesh_id == self.mesh_id
                and self.start_response.routine_id == expected_routine
                and self.start_response.success
            )
        if self.property_name not in SCHEDULE_PAIRS:
            return False
        start_routine, end_routine = schedule_routine_ids(self.property_name, slot=self.slot)
        return bool(
            self.end_sent
            and self.start_response is not None
            and self.start_response.mesh_id == self.mesh_id
            and self.start_response.routine_id == start_routine
            and self.start_response.requires_followup
            and self.end_response is not None
            and self.end_response.mesh_id == self.mesh_id
            and self.end_response.routine_id == end_routine
            and self.end_response.success
        )


def parse_schedule_set(decrypted_response: bytes) -> ScheduleSetResponse:
    """APK g9.j.e 0x33 receiver: addr LE, status, action, routine.

    Response type 0x33 is required for timer, program, nightlight and dawn. Do not
    treat another opcode as a successful device acknowledgement.
    """
    if not isinstance(decrypted_response, (bytes, bytearray)):
        raise TypeError("schedule write reply must be bytes")
    raw = bytes(decrypted_response)
    if len(raw) < 6 or raw[0] != 0x33:
        raise ValueError("expected decrypted 0x33 schedule reply")
    routine = raw[5]
    if routine not in (2, 3, 4, 5, 6, 7, 8):
        raise ValueError("unexpected schedule-write routine ID")
    return ScheduleSetResponse(
        int.from_bytes(raw[1:3], "little"), raw[3], raw[4], routine, raw
    )


from .frames import ExtendedCommand, addressed_query


def schedule_get(destination: int, routine_id: int) -> ExtendedCommand:
    """APK i9.e/j9.e: 35 + addressLE16 + routine ID (read only).

    Routine 2 is timer; 3/4 are program slots; 5/6 nightlight; 7/8 dawn.
    Reading a routine never enables or writes the automation.
    """
    if type(routine_id) is not int or routine_id not in (2, 3, 4, 5, 6, 7, 8):
        raise ValueError("routine_id must be 2, 3, 4, 5, 6, 7 or 8")
    return addressed_query(destination, 0x35, bytes((routine_id,)))


def schedule_set(destination: int, settings) -> ExtendedCommand:
    """APK i9.r.c / j9.r.c: 33 + addressLE16 + exactly 10 fields.

    Encode a deliberately supplied protocol value. For routine 2 only,
    the APK forces relative time mode 0 in the outgoing packet. Retain
    all original settings and unrelated bits. No implicit start/end
    pairing, retries, clock setting, or write-through side effects.
    """

    if not isinstance(settings, ScheduleWritePart):
        raise TypeError("settings must be ScheduleWritePart")
    encoded_settings = settings.settings
    if settings.routine_id == 2:
        normalized = bytearray(encoded_settings)
        normalized[1] = _normalize_timer_time_byte(normalized[1])
        encoded_settings = bytes(normalized)
    return addressed_query(destination, 0x33, encoded_settings)
