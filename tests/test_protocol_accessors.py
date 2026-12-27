"""Public protocol inspection helpers: wire boundaries, no application policy."""
import pytest

from awox import (
    PresenceWritePart, ScheduleWritePart, build_time_with_timezone,
    is_valid_power_cut_scene, is_valid_timezone_rule, parse_schedule_read,
    power_cut_scene_with_changes, schedule_routine_ids,
)
from awox.power_cut import power_cut_set_mode
from awox.schedule import ScheduleRead


@pytest.mark.parametrize("value,valid", [
    (b"\x01\xff\xff\xff", True), (b"\x03\x00\xfe\xff", True),
    (b"\x00\x00\x00\x00", False), (b"\x05\x00\x00\x00", False),
    (b"\x01", False), (b"\x01" + bytes(4), False),
    (bytearray(b"\x01" + bytes(3)), False), (None, False), (True, False),
])
def test_scene_validator_agrees_with_encoder(value, valid):
    assert is_valid_power_cut_scene(value) is valid
    if valid:
        assert power_cut_scene_with_changes(value) == value
        power_cut_set_mode(1, "scene", value)
    else:
        with pytest.raises(ValueError):
            power_cut_set_mode(1, "scene", value)


@pytest.mark.parametrize("cls,data", [
    (ScheduleWritePart, bytes.fromhex("85 79 86 82 ff 01 ff fe 01")),
    (ScheduleWritePart, bytes.fromhex("82 10 ff 82 ff 01 ff fe 01")),
    (PresenceWritePart, bytes.fromhex("81 ff e9 50 b9 00 00 00 0f 0f c0 3f 84")),
])
def test_configuration_bytes_exclude_only_transfer_counter(cls, data):
    for counter in (0, 0x10, 0x11, 0xff):
        part = cls(data + bytes([counter]))
        assert part.configuration_bytes == data
        assert part.settings == data + bytes([counter])
    changed = data[:-1] + bytes([data[-1] ^ 1])
    assert cls(changed + b"\x00").configuration_bytes != data


@pytest.mark.parametrize("name,slot,expected", [
    ("timer", 1, (2,)), ("program", 1, (3,)), ("program", 2, (4,)),
    ("nightlight", 1, (5, 6)), ("dawn_simulator", 1, (7, 8)),
])
def test_native_routine_ids_and_read_completion(name, slot, expected):
    assert schedule_routine_ids(name, slot=slot) == expected
    parts = [
        parse_schedule_read(b"\x35\x01\x00" + bytes([routine]) + bytes(9))
        for routine in expected
    ]
    assert ScheduleRead(1, name, parts[0], parts[1] if len(parts) == 2 else None,
                        slot=slot).complete


@pytest.mark.parametrize("slot", [True, 0, 3, "1", None])
def test_invalid_program_slot(slot):
    with pytest.raises(ValueError):
        schedule_routine_ids("program", slot=slot)


def test_unknown_schedule():
    with pytest.raises(ValueError):
        schedule_routine_ids("unknown")


@pytest.mark.parametrize("routine,mode,hour,minute,enabled,expected", [
    (5, 1, 23, 59, True, (23, 59)), (3, 1, 0, 0, False, (0, 0)),
    (6, 1, 31, 63, False, None), (6, 1, 24, 0, True, None),
    (5, 1, 23, 60, True, None), (5, 2, 6, 30, True, None),
    (5, 3, 6, 30, True, None), (5, 0, 6, 30, True, None),
    (2, 1, 6, 30, True, None),
])
def test_clock_time_only_for_known_clock_mode(routine, mode, hour, minute,
                                                enabled, expected):
    frame = b"\x35\x01\x00" + bytes([
        routine | (0x80 if enabled else 0), (minute << 2) | mode, hour | 0x80,
    ]) + bytes(7)
    part = parse_schedule_read(frame)
    assert part.clock_time == expected
    assert part.raw_response == frame


def test_error_is_not_clock_time():
    assert parse_schedule_read(b"\x35\x01\x00\xff\x94\x05").clock_time is None


@pytest.mark.parametrize("value,valid", [
    ("UTC0", True), ("A" * 30, True), ("!", True), ("~", True),
    ("", False), ("A" * 31, False), ("UTC 0", False), ("UTC\n", False),
    ("\x7f", False), ("\x00", False), ("Ö", False), (b"UTC0", False),
    (None, False), (42, False),
])
def test_timezone_wire_check_agrees_with_encoder(value, valid):
    assert is_valid_timezone_rule(value) is valid
    if valid:
        build_time_with_timezone(1700000000000, value)
    else:
        with pytest.raises((TypeError, ValueError)):
            build_time_with_timezone(1700000000000, value)
