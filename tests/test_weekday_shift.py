"""Opt-in paired-schedule weekday calculation, no device I/O."""
import pytest
from awox import ScheduleWritePart, parse_schedule_read, schedule_end_weekdays_mask


@pytest.mark.parametrize('mask', range(128))
def test_all_masks(mask):
    expected = sum(1 << ((i+1) % 7) for i in range(7) if mask & (1 << i))
    assert schedule_end_weekdays_mask(mask, (23, 59), (0, 0)) == expected
    assert schedule_end_weekdays_mask(mask, (0, 0), (23, 59)) == mask
    assert schedule_end_weekdays_mask(mask, (12, 0), (12, 0)) == mask
    assert expected.bit_count() == mask.bit_count()


@pytest.mark.parametrize('mask', [-1, 128, 255, True, 2.0, None, '2'])
def test_invalid_masks(mask):
    with pytest.raises(ValueError):
        schedule_end_weekdays_mask(mask, (22, 0), (6, 0))


@pytest.mark.parametrize('time', [(24, 0), (31, 63), (0, 60), (-1, 0), (0, -1),
                                  (True, 0), (1, 2.0), (1,), (1, 2, 3), '22:00', None, [22, 0]])
def test_invalid_times(time):
    with pytest.raises(ValueError):
        schedule_end_weekdays_mask(2, time, (6, 0))
    with pytest.raises(ValueError):
        schedule_end_weekdays_mask(2, (22, 0), time)


@pytest.mark.parametrize('ids', [(5, 6), (7, 8)])
@pytest.mark.parametrize('repeat', [False, True])
@pytest.mark.parametrize('enabled', [False, True])
def test_explicit_shift_preserves_other_bytes(ids, repeat, enabled):
    start = ScheduleWritePart.clock(ids[0], 22, 0, bytes.fromhex('01 50 4D 01'),
                                    enabled=enabled, repeat=repeat, weekdays_mask=0x2a)
    original = ScheduleWritePart.clock(ids[1], 6, 0, bytes.fromhex('00 FF FF FF'),
                                       enabled=enabled, repeat=repeat, weekdays_mask=0x2a)
    end = original.with_changes(weekdays_mask=schedule_end_weekdays_mask(0x2a, (22, 0), (6, 0)))
    def decode(part):
        return parse_schedule_read(b'\x35\x34\x12'+part.settings)
    assert decode(start).weekdays_mask == decode(original).weekdays_mask == 0x2a
    assert decode(end).weekdays_mask == 0x54
    assert decode(end).repeat is repeat
    assert decode(end).enabled is enabled
    assert end.settings[:3] + end.settings[4:] == original.settings[:3] + original.settings[4:]
    never = end.with_changes(never_off=True)
    assert decode(never).never_off is True
