"""Local.6: canonical parameters and pure schedule semantics, no BLE hardware."""
import pytest
from awox import ScheduleRead, ScheduleWritePart, parse_schedule_read, lighting
from awox.targets import MeshTarget
from unittest.mock import AsyncMock
import asyncio

OFF = bytes.fromhex("00 FF FF FF")
ON = bytes.fromhex("01 50 4D 01")
ADDR = 0x1234

def decode(part):
    return parse_schedule_read(b"\x35" + ADDR.to_bytes(2,"little") + part.settings)

@pytest.mark.parametrize("routine", [6,8])
def test_never_off_roundtrip(routine):
    original=ScheduleWritePart.clock(routine,7,30,OFF,enabled=True,weekdays_mask=0x22,repeat=True,transition_minutes=13)
    changed=original.with_changes(never_off=True)
    got=decode(changed)
    assert got.never_off and got.is_clock_sentinel and got.enabled is False
    assert (got.hour,got.minute,got.time_mode)==(31,63,1)
    assert changed.settings[3:]==original.settings[3:]
    assert changed.with_changes(never_off=False,clock_time=(7,30),enabled=True)==original
    assert ScheduleWritePart.from_read(got)==changed
    for kw in ({"never_off":False},{"never_off":True,"enabled":True},{"never_off":True,"clock_time":(1,0)}):
        with pytest.raises(ValueError): changed.with_changes(**kw)
    with pytest.raises(TypeError): original.with_changes(never_off=1)

@pytest.mark.parametrize("kind,ids", [("nightlight",(5,6)),("dawn_simulator",(7,8))])
def test_pair_enable_preserves_weekdays_and_never_off(kind,ids):
    start=ScheduleWritePart.clock(ids[0],23,59,ON,enabled=False,weekdays_mask=2)
    end=ScheduleWritePart.clock(ids[1],0,1,OFF,enabled=False,weekdays_mask=2)
    pair=ScheduleRead(ADDR,kind,decode(start),decode(end))
    a,b=pair.write_parts_with_enabled(True)
    assert a.enabled and b.enabled
    assert decode(a).weekdays_mask==decode(b).weekdays_mask==2
    never=end.with_changes(never_off=True)
    pair=ScheduleRead(ADDR,kind,decode(start),decode(never))
    assert pair.never_off
    a,b=pair.write_parts_with_enabled(True)
    assert a.enabled and not b.enabled and b==never
    assert all(not x.enabled for x in pair.write_parts_with_enabled(False))
    with pytest.raises(ValueError): ScheduleRead(ADDR,kind,decode(start),None).write_parts_with_enabled(True)

def test_timer_remainder_and_transition():
    a=ScheduleWritePart.timer(10,ON,enabled=True,transition_minutes=63)
    assert a==ScheduleWritePart.timer(10,ON,enabled=True).with_changes(transition_minutes=63)
    with pytest.raises(TypeError): ScheduleWritePart.timer(10,ON,enabled=True,fade_minutes=63)
    with pytest.raises(TypeError): ScheduleWritePart.clock(3,1,0,ON,enabled=True,fade_minutes=63)
    part=decode(a)
    assert part.transition_minutes==63
    assert not hasattr(part,"fade_minutes")
    assert part.remaining_minutes==10
    assert ScheduleRead(ADDR,"timer",part,None).remaining_minutes==10
    assert decode(ScheduleWritePart.clock(3,1,0,ON,enabled=False)).remaining_minutes is None
    with pytest.raises(TypeError): a.with_changes(fade_minutes=1)
    with pytest.raises(ValueError): a.with_changes(never_off=True)
    assert a.with_changes(brightness_percent=0).settings[6]==0
    assert a.with_changes(brightness_percent=None).settings[6]==255

@pytest.mark.parametrize("name,args", [("brightness_payload_native",(128,)),("temperature_payload_mired",(333,)),("color_payload_native",(84,254)),("build_brightness_native",(bytes(range(16)),ADDR,128)),("build_brightness_percent",(bytes(range(16)),ADDR,50)),("build_temperature_mired",(bytes(range(16)),ADDR,333)),("build_temperature_kelvin",(bytes(range(16)),ADDR,3000)),("build_temperature_percent",(bytes(range(16)),ADDR,50)),("build_color_native",(bytes(range(16)),ADDR,84,254)),("build_color_rgb",(bytes(range(16)),ADDR,0,255,0)),("set",(ADDR,"white_brightness",50)),("color_hsv",(ADDR,120,1)),("transition_bytes",())])
def test_direct_old_keyword_rejected(name,args):
    f=getattr(lighting,name)
    for t in (0,200,1000,6553500):
        f(*args,transition_ms=t)
    with pytest.raises(TypeError): f(*args,transition=200)

def test_target_old_keyword_rejected():
    async def go():
        target=MeshTarget(None,ADDR)
        target._send=AsyncMock()
        for name,args in [("set_brightness_raw",(128,)),("set_brightness_percent",(50,)),("set_color_temperature_mired",(333,)),("set_color_temperature_kelvin",(3000,)),("set_color_temperature_percent",(50,)),("set_hs_raw",(84,254)),("set_hs",(120,100)),("set_rgb",(0,255,0))]:
            f=getattr(target,name)
            await f(*args,transition_ms=1000)
            first=target._send.call_args
            with pytest.raises(TypeError):
                await f(*args,transition=1000)
            assert first==target._send.call_args
    asyncio.run(go())


def test_removed_transition_constants():
    assert not hasattr(lighting, "DEFAULT_TRANSITION")
    assert not hasattr(lighting, "MAX_TRANSITION")


@pytest.mark.parametrize("routine", [6, 8])
@pytest.mark.parametrize("enabled", [0, 1, None, "yes", 0.0, 1.0])
def test_never_off_rejects_non_boolean_enabled(routine, enabled):
    end = ScheduleWritePart.clock(routine, 7, 30, OFF, enabled=True)
    with pytest.raises(TypeError, match="enabled must be bool"):
        end.with_changes(never_off=True, enabled=enabled)


@pytest.mark.parametrize("routine", [6, 8])
def test_never_off_requires_valid_time_for_explicit_activation(routine):
    original = ScheduleWritePart.clock(routine, 7, 30, OFF, enabled=True,
                                       weekdays_mask=0x22, repeat=True,
                                       transition_minutes=13)
    never = original.with_changes(never_off=True, enabled=False)
    assert never == original.with_changes(never_off=True)
    with pytest.raises(ValueError, match="clock_time"):
        never.with_changes(enabled=True)
    with pytest.raises(ValueError):
        never.with_changes(enabled=True, clock_time=(31, 63))
    assert never.with_changes(enabled=True, clock_time=(7, 30)) == original
    assert never.with_changes(enabled=False) == never
    # Preserve raw readback even if the device reports an enabled marker.
    raw = bytearray(never.settings)
    raw[0] |= 0x80
    raw[2] |= 0xE0
    reported = ScheduleWritePart.from_read(decode(ScheduleWritePart(bytes(raw))))
    assert reported.settings == bytes(raw)
    assert reported.with_changes() == reported
    changed = reported.with_changes(transition_minutes=5)
    assert changed.settings[:4] + changed.settings[5:] == raw[:4] + raw[5:]
    with pytest.raises(ValueError, match="clock_time"):
        reported.with_changes(enabled=True)
    disabled = reported.with_changes(enabled=False)
    assert decode(disabled).never_off is True
    assert disabled.settings[1:] == reported.settings[1:]
    fixed = reported.with_changes(enabled=True, clock_time=(7, 30))
    assert fixed.settings[2] & 0xE0 == 0xE0
    assert not decode(fixed).is_clock_sentinel


@pytest.mark.parametrize("routine", [3, 5, 6, 7, 8])
def test_clock_transition_defaults_to_zero(routine):
    default = ScheduleWritePart.clock(routine, 7, 30, ON, enabled=True)
    explicit = ScheduleWritePart.clock(routine, 7, 30, ON, enabled=True,
                                      transition_minutes=0)
    assert default == explicit
    assert decode(default).transition_minutes == 0


def test_timer_transition_default_and_disabled_remainder():
    default = ScheduleWritePart.timer(10, ON, enabled=False)
    explicit = ScheduleWritePart.timer(10, ON, enabled=False, transition_minutes=0)
    assert default == explicit
    part = decode(default)
    assert part.enabled is False
    assert part.transition_minutes == 0
    assert part.remaining_minutes == 10
    assert ScheduleRead(ADDR, "timer", part, None).remaining_minutes == 10
    assert ScheduleRead(ADDR + 1, "timer", part, None).remaining_minutes is None


@pytest.mark.parametrize("builder,args", [
    (ScheduleWritePart.timer, (10, ON)),
    (ScheduleWritePart.clock, (3, 7, 30, ON)),
])
@pytest.mark.parametrize("transition", [-1, 64, None, True])
def test_constructor_invalid_transition(builder, args, transition):
    with pytest.raises(ValueError, match="transition_minutes"):
        builder(*args, enabled=True, transition_minutes=transition)
