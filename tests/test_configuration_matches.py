"""Pure configuration readback comparisons; no device I/O."""
from dataclasses import replace

import pytest

from awox import (
    PresenceWritePart, ScheduleRead, ScheduleWritePart,
    parse_presence_read, parse_schedule_read,
)
from awox.schedule import schedule_set

ADDRESS = 0x1234
LIGHT = bytes.fromhex('01 32 72 01')


def schedule_reply(settings, address=ADDRESS, trailer=b''):
    return parse_schedule_read(b'\x35' + address.to_bytes(2, 'little') + settings + trailer)


def presence_reply(settings, address=ADDRESS):
    return parse_presence_read(b'\x3c' + address.to_bytes(2, 'little') + settings)


def changed(settings, index, mask):
    raw = bytearray(settings)
    raw[index] ^= mask
    return bytes(raw)


def timer_bytes(part, minutes):
    raw = bytearray(part.settings)
    raw[1] = (raw[1] & 15) | ((minutes >> 8) << 4)
    raw[2] = minutes & 255
    return bytes(raw)


@pytest.mark.parametrize('routine', range(3, 9))
def test_clock_native_bits_and_transfer_counter(routine):
    part = ScheduleWritePart.clock(routine, 23, 59, LIGHT, enabled=True,
                                   weekdays_mask=0x41, repeat=True,
                                   transition_minutes=63)
    assert part.matches(schedule_reply(part.settings))
    assert part.matches(schedule_reply(part.settings[:9] + b'\x11', trailer=b'\xaa'*4))
    # Every stored bit matters except a known directional normalization.
    for index in range(9):
        for bit in range(8):
            raw = changed(part.settings, index, 1 << bit)
            if index == 0 and raw[0] & 127 not in range(2, 9):
                continue
            assert not part.matches(schedule_reply(raw)), (routine, index, bit)


@pytest.mark.parametrize('routine', range(3, 9))
def test_clock_hour_bit_clearing(routine):
    part = ScheduleWritePart.clock(routine, 12, 30, LIGHT, enabled=False)
    flagged = ScheduleWritePart(changed(part.settings, 2, 0x40))
    assert flagged.matches(schedule_reply(flagged.settings))
    assert flagged.matches(schedule_reply(part.settings)) == (routine in (3, 4))
    assert not part.matches(schedule_reply(flagged.settings))
    # Other extra hour bits still compare exactly.
    assert not flagged.matches(schedule_reply(changed(flagged.settings, 2, 0x20)))
    assert not flagged.matches(schedule_reply(changed(flagged.settings, 2, 0x80)))
    # Do not normalize hour bit 6 in an unknown or relative time mode.
    unknown_mode = ScheduleWritePart(changed(flagged.settings, 1, 0x03))
    assert not unknown_mode.matches(schedule_reply(changed(unknown_mode.settings, 2, 0x40)))


@pytest.mark.parametrize('enabled', [False, True])
@pytest.mark.parametrize(('duration', 'active_readbacks'), [
    (1, {1}), (2, {1, 2}), (5, {4, 5}), (255, {254, 255}),
    (256, {255, 256, 257}), (257, {256, 257}), (512, {511, 512, 513}),
    (768, {767, 768, 769}), (1024, {1023, 1024, 1025}),
    (1280, {1279, 1280, 1281}), (1439, {1438, 1439}),
])
def test_timer_boundaries(enabled, duration, active_readbacks):
    part = ScheduleWritePart.timer(duration, LIGHT, enabled=enabled)
    accepted = active_readbacks if enabled else {duration}
    candidates = {0, 1, 1439, 1440, 4095} | set(range(max(0, duration - 2), duration + 3))
    for remaining in candidates:
        read = schedule_reply(timer_bytes(part, remaining))
        assert part.matches(read) == (remaining in accepted)
    assert not part.matches(schedule_reply(changed(part.settings, 0, 0x80)))
    for index in (3, 4, 5, 6, 7, 8):
        assert not part.matches(schedule_reply(changed(part.settings, index, 0x80)))
    assert part.matches(schedule_reply(part.settings[:9] + b'\x21'))
    assert not part.matches(schedule_reply(changed(part.settings, 1, 0x04)))


def test_timer_duration_range_and_wire_normalization():
    part = ScheduleWritePart.timer(256, LIGHT, enabled=True)
    # Only the outgoing mode bits are normalized; preserve bits 2/3.
    raw_part = ScheduleWritePart(changed(part.settings, 1, 0x0F))
    wire = schedule_set(ADDRESS, raw_part).plaintext[-10:]
    assert wire[1] == (raw_part.settings[1] & 0xFC)
    assert raw_part.matches(schedule_reply(wire))
    assert not raw_part.matches(schedule_reply(raw_part.settings))
    assert not raw_part.matches(schedule_reply(part.settings))
    for invalid in (0, 1440, 4095):
        invalid_part = ScheduleWritePart(timer_bytes(part, invalid))
        assert not invalid_part.matches(schedule_reply(invalid_part.settings))


def test_timer_normalization_preserves_all_non_mode_bits():
    part = ScheduleWritePart.timer(256, LIGHT, enabled=True)
    for value in range(256):
        expected = part.settings[:1] + bytes((value,)) + part.settings[2:]
        write = ScheduleWritePart(expected)
        wire = schedule_set(ADDRESS, write).plaintext[-10:]
        assert wire == expected[:1] + bytes((value & 0xFC,)) + expected[2:]
        duration = ((value & 0xF0) << 4) | expected[2]
        assert write.matches(schedule_reply(wire)) == (1 <= duration <= 1439)
        assert write.settings == expected


def test_never_off_and_light_sentinels():
    end = ScheduleWritePart.clock(6, 6, 0, b'\xff'*4, enabled=False)
    never = end.with_changes(never_off=True)
    assert never.matches(schedule_reply(never.settings))
    assert not never.matches(schedule_reply(end.settings))
    assert not never.matches(schedule_reply(changed(never.settings, 0, 0x80)))
    assert not never.matches(schedule_reply(changed(never.settings, 6, 0x01)))


@pytest.mark.parametrize('name,first,last', [('nightlight', 5, 6), ('dawn_simulator', 7, 8)])
def test_paired_read_completeness_and_separate_comparisons(name, first, last):
    start = ScheduleWritePart.clock(first, 22, 0, LIGHT, enabled=True, weekdays_mask=2)
    end = ScheduleWritePart.clock(last, 6, 0, bytes(4), enabled=True, weekdays_mask=4)
    s = schedule_reply(start.settings[:9] + b'\x10')
    e = schedule_reply(end.settings[:9] + b'\x11')
    read = ScheduleRead(ADDRESS, name, s, e)
    assert start.matches(read) and end.matches(read)
    assert start.matches(s) and end.matches(e)
    assert not start.matches(e) and not end.matches(s)
    for incomplete in (replace(read, end=None), replace(read, end=s),
                       replace(read, end=replace(e, mesh_id=ADDRESS+1)),
                       replace(read, end=parse_schedule_read(bytes((0x35,0x34,0x12,0xff,0x8b,last))))):
        assert not start.matches(incomplete)
        assert not end.matches(incomplete)
    changed_end = replace(read, end=schedule_reply(changed(end.settings, 3, 1)))
    assert start.matches(changed_end) and not end.matches(changed_end)


@pytest.mark.parametrize('routine,slot', [(2,1), (3,1), (4,2)])
def test_single_schedule_read(routine, slot):
    part = (ScheduleWritePart.timer(5, LIGHT, enabled=True) if routine == 2
            else ScheduleWritePart.clock(routine, 12, 0, LIGHT, enabled=True))
    read = ScheduleRead(ADDRESS, 'timer' if routine == 2 else 'program',
                        schedule_reply(part.settings), None, slot)
    assert part.matches(read)
    assert not part.matches(replace(read, end=read.start))
    assert not part.matches(replace(read, mesh_id=ADDRESS+1))
    if routine != 2:
        assert not part.matches(replace(read, slot=3-slot))
        assert not part.matches(replace(read, slot=0))


def test_presence_all_stored_bits_and_transfer_counter():
    part = PresenceWritePart.create(LIGHT, enabled=True, weekdays_mask=0x41,
                                    repeat=True, random_enabled=True).with_changes(slot_changes={0:True,47:True})
    assert part.matches(presence_reply(part.settings))
    assert part.matches(presence_reply(part.settings[:13] + b'\x21'))
    for index in range(13):
        for bit in range(8):
            raw = changed(part.settings, index, 1 << bit)
            if index == 0 and raw[0] & 127 != 1:
                continue
            assert not part.matches(presence_reply(raw)), (index, bit)


def test_missing_negative_wrong_type_and_malformed_readbacks():
    schedule = ScheduleWritePart.timer(5, LIGHT, enabled=True)
    presence = PresenceWritePart.create(LIGHT, enabled=True)
    s = schedule_reply(schedule.settings)
    p = presence_reply(presence.settings)
    for item in (None, p, b'', parse_schedule_read(b'\x35\x34\x12\xff\x8b\x02'),
                 replace(s, raw_response=b''), replace(s, raw_response=b'\x33'+s.raw_response[1:]),
                 replace(s, mesh_id=ADDRESS+1), replace(s, routine_id=3),
                 replace(s, error_code=0x8b)):
        assert not schedule.matches(item)
    for item in (None, s, b'', parse_presence_read(b'\x3c\x34\x12\xff\x8b\x01'),
                 replace(p, raw_response=b''), replace(p, raw_response=b'\x3b'+p.raw_response[1:]),
                 replace(p, mesh_id=ADDRESS+1), replace(p, routine_id=2),
                 replace(p, error_code=0x8b)):
        assert not presence.matches(item)


def test_ack_independent_and_no_mutation():
    from awox import Result, parse_schedule_set, parse_presence_set
    for part, reply, ack in (
        (ScheduleWritePart.timer(5, LIGHT, enabled=True), schedule_reply,
         parse_schedule_set(b'\x33\x34\x12\x7e\x33\x02')),
        (PresenceWritePart.create(LIGHT, enabled=True), presence_reply,
         parse_presence_set(b'\x3b\x34\x12\x7e\x3b\x01')),
    ):
        write = Result(ack.success, ack)
        before = part.settings
        read = reply(before)
        assert not write.success
        assert part.matches(read)
        assert part.settings == before
        assert not write.success and write.response.status_code == 0x7e
