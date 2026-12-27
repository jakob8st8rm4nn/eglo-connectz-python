# Scheduled routines

## Overview

This guide describes scheduled routines for EGLO connect.z lamps with product code `9620`. Available routines and device behavior depend on the model and firmware.

The lamp stores and executes schedules locally without a continuous Bluetooth connection. Reading a routine does not change its configuration or activation state.

| Routine | Routine ID | Lamp API |
| --- | --- | --- |
| Presence simulation | 1 | `read_presence_simulator()`, `set_presence_simulator()`, `write_presence_simulator()` |
| Timer | 2 | `read_timer()`, `set_timer()`, `write_timer()` |
| Time program, slot 1 | 3 | `read_program()`, `set_program()`, `write_program()` with `slot=1` |
| Time program, slot 2 | 4 | Same methods with `slot=2` |
| Nightlight | 5 / 6 | `read_nightlight()`, `set_nightlight()` |
| Dawn simulator | 7 / 8 | `read_dawn_simulator()`, `set_dawn_simulator()` |

- [Protocol layouts](#protocol-layouts)
- [Shared settings](#shared-settings)
- [Presence simulation](#presence-simulation)
- [Timer](#timer)
- [Time programs](#time-programs)
- [Nightlight and dawn simulator](#nightlight-and-dawn-simulator)
- [Device time and power interruptions](#device-time-and-power-interruptions)
- [Configuration replies and light status](#configuration-replies-and-light-status)
- [Immutable configuration editing](#immutable-configuration-editing)

## Protocol layouts

These layouts are the query data, excluding the common frame header; the
same opcode begins the decrypted response. See [Protocol format](PROTOCOL_FORMAT.md).
`address_LE16` denotes a two-byte little-endian destination or reply address.

| Operation | Query data | Decrypted response, minimum fields |
| --- | --- | --- |
| Read routine 2–8 | `35 address_LE16 routine_id` | `35 address_LE16 settings[10]` |
| Write routine 2–8 | `33 address_LE16 settings[10]` | `33 address_LE16 status action routine_id` |
| Read presence | `3C address_LE16 01` | `3C address_LE16 settings[14]` |
| Write presence | `3B address_LE16 settings[14]` | `3B address_LE16 status action 01` |

A read error has the layout `35 address_LE16 FF error_code routine_id`
(or `3C address_LE16 FF error_code 01`). Normal read responses require at
least 13 bytes for schedules and 17 for presence, including opcode and address.
Errors and write replies require at least six bytes. The decoders check the
opcode, length and permitted routine identifier; remaining bytes are kept in
`raw_response`. A decoded error has `valid=False`.

### Schedule settings (10 bytes)

Offsets start at the first settings byte, after the address.

| Offset | Meaning |
| ---: | --- |
| 0 | Bits 0–6 routine ID; bit 7 enabled |
| 1–2 | Packed time, described below |
| 3 | Bits 0–6 weekday mask; bit 7 repeat |
| 4 | Bits 0–5 transition minutes; upper two bits retained |
| 5–8 | Four stored light bytes |
| 9 | Bits 0–3 current part; bits 4–7 total parts |

For relative time (mode 0), duration is the high nibble of byte 1 followed
by all eight bits of byte 2: `((byte1 >> 4) << 8) | byte2`. Routine 2 is
decoded as relative time regardless of its raw mode bits; its encoder
clears bits 0–1 of byte 1. The typed timer builder accepts 1–1439 minutes.
For other routines, bits 0–1 of byte 1 give the mode; nonzero modes decode
minute from bits 2–7 of byte 1 and hour from bits 0–4 of byte 2.
The typed clock builder uses mode 1. `clock_time` requires mode 1 and a
valid hour and minute; it does not interpret other raw modes as valid clock
settings. Bit 6 of byte 2 is exposed as `clock_extra_flag` for nonzero
time modes without assigning it a function. Unknown bits are preserved on
unrelated edits. End routines 6 and 8 use the reserved 31:63 marker
(byte 1 = `0xFD`, byte 2 low five bits = `0x1F`) for
[never-off](#never-off-behavior).

The paired write convenience methods set the final byte to `0x10` for
the start and `0x11` for the end; the pure frame builder does not create
a second part. The counter byte is excluded from configuration comparison.

### Presence settings (14 bytes)

| Offset | Meaning |
| ---: | --- |
| 0 | Bits 0–6 routine ID (1); bit 7 enabled |
| 1 | Bits 0–6 weekday mask; bit 7 repeat |
| 2–5 | Four stored light bytes |
| 6–11 | 48 half-hour slot bits, earliest slot first |
| 12 | Bit 0 random enabled; other bits retained |
| 13 | Bits 0–3 current part; bits 4–7 total parts |

Slot index `i` is bit `i % 8` of settings byte `6 + i // 8`.
The final byte is excluded from configuration comparison. Presence has
no packed schedule time or transition field.

### Stored light bytes

| Offset | Meaning |
| ---: | --- |
| 0 | Bit 0 power action; bit 1 color; bit 2 sequence; bit 4 candle; other bits retained |
| 1 | Brightness percent (0–100); FF sentinel |
| 2–3 | White: mired LE16; color: native hue and saturation; sequence: preset wire code in byte 2 |

The decoder gives sequence mode priority over color if both bits are set.
Unknown or out-of-range values are retained in `LightSettings.raw_bytes`,
not exposed as valid numeric fields. The sequence decoder exposes the
original preset byte and mapped preset (see the [preset mapping](PIR_BEHAVIOR.md#packed-light-scenes)); there is no typed routine sequence
builder. The white/HSV builders encode their respective mode and the
explicit power and candle flags. These four-byte fields are distinct from
[PIR packed scenes](PIR_BEHAVIOR.md#packed-light-scenes) and
[power-cut mode scenes](LIGHTING_BEHAVIOR.md#power-cut-configuration).

### Write replies

Status `0x00` is positive acknowledgement. Status `0x99` for a schedule
start (5 or 7) requests the second part; it is not itself a successful
completed pair. The `action` byte is not a transfer counter or necessarily
the same as the opcode. Other statuses are preserved unchanged. Presence
has no follow-up branch, including for `0x99`. See
[paired configuration access](#paired-configuration-access) for session
sequencing and [configuration comparison](#comparing-configuration-readbacks)
for stored readback rather than ACK semantics.

## Shared settings

### Activation and light actions

`enabled` controls routine activation. Where present, `power_on` specifies the stored light action; `LampStatus.is_on` reports the current light state. Disabling a routine does not change the light state.

### Weekdays and repetition

The seven bits of `weekdays_mask` select the local calendar days on which a routine can execute.

| Day | Bit | Mask value |
| --- | ---: | ---: |
| Sunday | 0 | 1 |
| Monday | 1 | 2 |
| Tuesday | 2 | 4 |
| Wednesday | 3 | 8 |
| Thursday | 4 | 16 |
| Friday | 5 | 32 |
| Saturday | 6 | 64 |

Combine days with bitwise OR. For example, Monday and Wednesday use `2 | 8 = 10`. A mask of 0 selects no days; 127 selects all seven. An enabled routine with an empty mask has no selected execution days.

With `repeat=False`, each time program, nightlight or dawn entry removes its execution weekday and disables itself when the last day is consumed. With `repeat=True`, it retains its weekday mask and enabled flag. Presence uses separate [day-boundary rules](#day-boundaries-and-repetition). The timer uses neither setting.

### Light settings

| Setting | Accepted input |
| --- | --- |
| `power_on` | Boolean on/off action, where applicable |
| `brightness_percent` | Integer 0–100, or `None` for the stored sentinel `0xFF` |
| `temperature_kelvin` | Integer 2200–6557 K within the protocol conversion range |
| `temperature_mired` | Integer 153–454 |
| `temperature_percent` | Integer 0–100, increasing in warmth. An explicit Kelvin range is optional. |
| `rgb` | Three integer channels, 0–255 |
| `hs` | Hue 0–360 degrees and saturation 0–100 percent |
| `candle_enabled` | Boolean stored candle flag |

Choose one temperature or color representation for an edit. Brightness is independent of that choice. Stored percent brightness and live raw brightness use different scales: for example, 50% can report raw 127. A transition can end one raw step away from the value reached by a direct change. An on action at 0% can leave the light on at its minimum level (raw 1). An off action switches the light off; the last brightness can remain in the reported status.

The stored brightness and temperature sentinels (`0xFF` and `0xFFFF`) can retain the current setting or produce a device-selected value, depending on the routine and action. The API does not assign either sentinel a numeric setting or a universal keep-current meaning. Preserve them when editing unrelated fields.

The stored candle flag does not determine the live effect. A routine can apply its lighting settings without activating the candle effect, and a time program can stop an already active candle effect. `LampStatus.candle_active` reports the current effect state.

### Transitions

Timer, time program, nightlight and dawn entries accept `transition_minutes` from 0 to 63. A transition duration of 0 specifies an immediate action. Direct light commands use `transition_ms` instead. Presence has no transition field.

| Starting state and target | Light behavior |
| --- | --- |
| Off to on | The light can start at low brightness and ramp towards the target. The target white temperature can apply immediately. |
| White to white | Brightness and color temperature can change progressively. |
| RGB to RGB | Brightness and hue can change progressively. |
| White to RGB or RGB to white | The mode change can apply the new mode and brightness immediately or after a short transition. |
| Any state to off | The light can switch off immediately despite a nonzero stored transition duration. |

A scheduled on transition begins when the action becomes due and can increase or decrease brightness. A one-time entry can consume its weekday and disable itself while its transition is still running.

## Presence simulation

Presence simulation uses a common selection of half-hour windows and light settings for all selected weekdays.

### Settings

| Setting | Meaning |
| --- | --- |
| `enabled` | Enables presence scheduling |
| `weekdays_mask` | Selected calendar days, 0–127 |
| `repeat` | Repeating or one-time day handling |
| `half_hour_slots` | Readback of all 48 slot states |
| `slot_changes` | Index-to-boolean edits to the selected slots, using indices 0–47 |
| `random_enabled` | Enables device-controlled shifts around window boundaries |
| Light settings | Shared lighting target for all windows |

### Time slots and execution

Slots are zero-indexed and cover the entire local calendar day in 30-minute increments.

| Slot | Local window |
| ---: | --- |
| 0 | 00:00–00:30 |
| 1 | 00:30–01:00 |
| 24 | 12:00–12:30 |
| 25 | 12:30–13:00 |
| 47 | 23:30–00:00 |

Use `with_changes(slot_changes={index: enabled})` to edit individual slots without replacing the other selections.

With `random_enabled=False`, consecutive slots form one window, with an on action at the beginning and an off action at the end. Slots 25 and 26 form 12:30–13:30; slots 25 and 27 form separate 12:30–13:00 and 13:30–14:00 windows.

Enabling the routine within an existing window need not turn the light on immediately. An empty weekday mask or empty slot selection can leave the routine enabled without producing any light action.

### Random timing

With `random_enabled=True`, switching can occur before or after a slot boundary. A selected window defines the schedule, not an exact on or off time. For example, a 12:00–12:30 window can begin shortly before noon or several minutes later and end after 12:30. The device exposes no fixed maximum offset. Random timing applies to both one-time and repeating presence.

A randomized off event can move into the next calendar day. When that day is excluded, the light can remain on, or the randomized on event can fail to occur. In one-time mode, weekday consumption can still occur even without a light action.

### Day boundaries and repetition

Unlike the other weekday-based routines, one-time presence does not consume its weekday when an individual window ends. Weekday consumption occurs at day rollover and depends on the selected days.

| One-time selection before rollover | Rollover | Selection afterward | Enabled afterward |
| --- | --- | --- | --- |
| Wednesday | Wednesday to Thursday | Empty | No |
| Wednesday, Thursday | Wednesday to Thursday | Wednesday, Thursday | Yes |
| Wednesday, Friday | Wednesday to Thursday | Friday | Yes |
| Wednesday, Thursday | Thursday to Friday | Wednesday | Yes |

The mask can therefore retain a day that has already started or passed. When no selected days remain, the routine can disable itself while retaining the slot selection. With `repeat=True`, the weekday mask stays set.

For a continuous 23:30–00:30 window, select slots 47 and 0 and include both calendar days. With random timing disabled and both days selected, the light can remain on across midnight and switch off at 00:30. With only the first day selected, the routine can disable itself at midnight without switching the light off. Automatic deactivation does not guarantee an off action.

### Manual light control and power return

Manual light changes can remain in effect until the window ends. The next window applies the stored target again.

The configuration can persist across a power interruption. Returning power within a selected window does not guarantee that its on action runs again.

### Configuration access limitations

Reading the presence configuration can fail with response code `0x8B`. Writing a valid configuration can fail with response code `0x7E`. These conditions can occur after power interruptions. A read can succeed while a subsequent write fails.

An unsuccessful read leaves the current configuration unknown; an unsuccessful disable can leave the previous schedule active. Neither an enabled or readable configuration nor a failed read establishes whether the next scheduled light action will execute.

Device clock initialization using `0x29` and `0x30`, followed by writing a valid presence configuration, can restore configuration access. The library exposes the individual protocol operations and does not perform automatic recovery. A positive write acknowledgement and matching readback confirm the stored configuration, not future execution.

See [Example 25](../examples/app_25_presence_simulator.py).

## Timer

The timer schedules one light action after a specified duration. It has no weekday or repeat setting.

### Settings

| Setting | Meaning |
| --- | --- |
| `enabled` | Starts or stops the countdown when written |
| `duration_minutes` | Configured duration, 1–1439 minutes |
| `remaining_minutes` | Device-reported minutes. Remaining time while active, stored duration while disabled. |
| `power_on` | On or off action at expiry |
| `transition_minutes` | Stored transition duration, 0–63 minutes |
| Light settings | Target lighting for an on action |

### Starting, restarting and stopping

Writing an enabled timer starts or restarts its countdown with the submitted duration, even if the duration is unchanged.

Writing a disabled configuration stops the timer and stores the submitted duration. An edit built from an active readback carries the remaining value. For example, stopping a three-minute timer with two minutes remaining stores two minutes unless the original duration is explicitly supplied.

### Countdown and expiration

| Phase of a three-minute off timer | Enabled | Reported minutes | Light action |
| --- | --- | ---: | --- |
| Stored before activation | No | 3 | None |
| Running, after the first reported decrement | Yes | 2 | Pending |
| After natural expiry | No | 3 | Off |

The remaining value changes at device-clock minute boundaries. A two-minute timer can report one minute before a full minute has elapsed. The readback is not a second-resolution countdown, and the API does not expose a conversion to an exact wall-clock deadline.

At natural expiry, the lamp starts the stored light action, disables the timer and reports the originally configured duration again. A light transition begins at expiry. The countdown and the subsequent transition are separate phases.

### Device time and power return

The timer depends on device time. Advancing or delaying the device clock during a countdown can shorten or lengthen the elapsed duration. Moving the clock forward past the deadline can leave the timer active with a remaining value close to 24 hours. An ordinary midnight rollover can occur during a running timer.

After a power interruption, the timer can be disabled while the configured duration remains stored.

See [Example 21](../examples/app_21_timer.py).

## Time programs

Each time program executes an on or off action at a local clock time on selected weekdays.

### Slots and settings

Use `slot=1` for routine ID 3 (the default) and `slot=2` for routine ID 4 on session and lamp calls. The routine ID in a write must match the selected slot. Use `ScheduleWritePart.clock(4, ...)` for new slot 2 settings or `ScheduleWritePart.from_read()` to edit a part read from that slot.

| Setting | Meaning |
| --- | --- |
| `enabled` | Whether the slot is active |
| `clock_time` | Local `(hour, minute)`, 00:00–23:59 |
| `weekdays_mask` | Selected execution days, 0–127 |
| `repeat` | Whether executed weekdays stay selected |
| `power_on` | On or off action at the scheduled time |
| `transition_minutes` | Stored transition duration, 0–63 minutes |
| Light settings | Target lighting for an on action |

### Execution, repetition and editing

Writing a slot replaces that slot's configuration without changing the other slot. Each slot executes and consumes weekdays independently. Disabling a slot cancels its pending actions. An enabled slot with an empty weekday mask does not execute.

A one-time program runs once per selected day, not once for the entire weekday selection.

| One-time selection before a Wednesday occurrence | Selection afterward | Enabled afterward |
| --- | --- | --- |
| Wednesday | Empty | No |
| Wednesday, Thursday | Thursday | Yes |

After the final day is consumed, the clock time and lighting remain stored. To reuse the program, supply weekdays as well as enabling the slot.

### Device time and power return

Saved programs can resume their schedules after a short power interruption. An occurrence missed while the lamp has no power need not run on power return, and its weekday can remain selected. A forward clock correction can skip an occurrence; a backward correction can allow a repeating program to execute again when its time is reached.

See [Example 22](../examples/app_22_program.py).

## Nightlight and dawn simulator

Nightlight uses start/end entries 5/6; dawn simulator uses start/end entries 7/8.

### Start and end settings

Each entry has independent settings.

| Setting | Start | End |
| --- | --- | --- |
| `enabled` | Enables the scheduled on action | Enables the scheduled off action |
| `clock_time` | When the light action or transition starts | When the off action is due |
| `weekdays_mask`, `repeat` | Apply to the start entry | Apply to the end entry |
| `transition_minutes` | Stored start transition, 0–63 minutes | Stored end transition field, 0–63 minutes |
| Light settings | Target lighting for the start | Use an off action for the end |
| `never_off` | Unavailable | Disables the end and stores its reserved time marker |

### Nightlight and dawn behavior

Nightlight applies its stored lighting settings at the start time. Dawn starts, rather than completes, its brightness transition at that time. A dawn ramp can last up to 63 minutes and can decrease brightness. Both routines can switch off immediately despite a nonzero end transition field.

### Independent activation and repetition

Start and end execute independently. An enabled end can switch the lamp off even if the corresponding start did not run. In one-time mode, the entries consume their own weekdays when they execute.

| Stage of a one-day window with start before end | Start enabled | End enabled |
| --- | --- | --- |
| Before the start | Yes | Yes |
| After the start | No | Yes |
| After the end | No | No |

With Friday and Saturday selected, Friday's start removes Friday from its own mask; the end retains both days until its own Friday action.

Editing the start can preserve a pending end. Supply weekdays when re-enabling a consumed entry.

### Midnight crossover

Weekday masks belong to individual entries, not to the window as a whole.
Use the opt-in `schedule_end_weekdays_mask(weekdays_mask, start_time, end_time)` helper for nightlight and dawn. The mask is a seven-bit integer (Sunday bit 0, Saturday bit 6); clock times are `(hour, minute)` tuples. If the end is earlier than the start, the end mask rotates one day forward. Otherwise it is unchanged. For example:

```python
from awox import schedule_end_weekdays_mask

weekdays_mask = 0x2A  # Monday, Wednesday, Friday
start_time = (22, 0)
end_time = (6, 0)
start = start.with_changes(clock_time=start_time, weekdays_mask=weekdays_mask)
end = end.with_changes(
    clock_time=end_time,
    weekdays_mask=schedule_end_weekdays_mask(weekdays_mask, start_time, end_time),
)
# End weekdays: Tuesday, Thursday, Saturday (0x54).
```

All seven days (0x7F) remain all seven days; an empty mask remains empty. Invalid clock times, sentinel times and masks outside 0..127 are rejected. Equal times are not shifted; the helper does not impose an execution order. The helper does not change repeat or enabled flags, and does not send anything. For never-off, use `end.with_changes(never_off=True)` instead. Raw reads and writes, `with_changes()` and `write_parts_with_enabled()` never shift days implicitly.

Both repeating and nonrepeating clock routine pairs use this mask calculation. Enabling a window after its intended start can cause the end action to execute before the next start. The helper does not perform calendar-aware first-run handling.

Equal start and end times can trigger both actions in the same minute. No execution order is guaranteed.

### Never-off behavior

For a start without an automatic off time, use `end.with_changes(never_off=True)`. This disables the end and stores the reserved time marker (time mode 1, hour 31, minute 63). To enable that end again, supply a valid `clock_time` in the enable edit. See [schedule read and edit semantics](#schedule-read-and-edit-semantics) for the enable and restoration helpers.

## Device time and power interruptions

Clock-based routines use local device time. The library exposes time writes with a UTC offset or explicit timezone rule, but no clock read operation. GATT completion and clock acknowledgements do not independently establish the lamp's current time. See the clock operations below.

After power return, stored configuration, routine activation, usable device time and light action execution are distinct. The lamp's power-cut mode can determine the initial light state independently of scheduled actions. Retention of a routine's configuration does not guarantee that occurrences missed during the interruption will be executed.

### Clock writes

The two clock commands contain no destination. They operate in the
connected peer context; no device-specific routing is inferred from their
payloads. Both accept an explicit Unix timestamp in milliseconds,
converted to unsigned 32-bit seconds since 2000-01-01 00:00:00 UTC.
Out-of-range timestamps are rejected rather than wrapped.

| Operation | Query data | Completion |
| --- | --- | --- |
| `set_time(unix_milliseconds, offset_seconds)` | `30 seconds_LE32 offset_LE32 00` | GATT write |
| `write_time_with_timezone(unix_milliseconds, posix_rule)` | `29 seconds_LE32 rule[32]` | GATT write |
| `set_time_with_timezone(unix_milliseconds, posix_rule, timeout=15)` | Same `0x29` data | Wait for `0x29` status |

The `0x30` offset is signed 32-bit seconds east of UTC, including
the current daylight-saving offset. The `0x29` rule field is zero-padded
to 32 bytes and accepts 1–30 printable non-space ASCII characters.
`is_valid_timezone_rule()` checks only this wire constraint, not POSIX
grammar or the device's interpretation.

`parse_time29_ack(notification)` reads the third payload byte (after the
opcode) as a `Time29Ack` status. Zero is positive. Other opcodes and
payloads shorter than three bytes are rejected. The response has no
transaction identifier or explicit source address. The confirmed call
returns `Result[Time29Ack]` with a positive reply deadline of at most
60 seconds. The GATT watchdog and write-lock wait are separate.

[Example 20](../examples/app_20_sync_time_with_timezone.py) illustrates
both writes for an ATT MTU of at least 43: start the `0x29` ACK wait as a
task and send `0x30` about 250 ms later, independently of the `0x29`
result, using the same timestamp. The offset-only procedure uses `0x30`
when that MTU is unavailable. The example requires the sufficient MTU;
neither the example nor the builders perform automatic fallback or retry.

### Timezone formatting

The `timezone_rule` helpers are pure formatters. They do not acquire the
current clock or resolve an IANA timezone, translate an entire timezone
database, or validate the device's handling of a generated rule.

- `apk_posix_offset()` uses the inverse of the UTC-offset sign:
  UTC+01:00 becomes `-1`, UTC−05:30 becomes `5:30`.
- `format_apk_fixed_timezone()` creates `UTC` followed by the POSIX
  offset. It returns `None` when a future transition prevents a fixed
  rule from being representative.
- `AndroidTransitionRule` contains a month, day indicator, optional
  ISO weekday (Monday 1 through Sunday 7), local time in seconds,
  `WALL`, `STANDARD` or `UTC` time definition, and the standard,
  before and after offsets in seconds. End-of-day midnight can be
  specified separately.
- `format_apk_transition()` produces `Mmonth.week.weekday` or
  `Jday` (non-leap-year ordinal) when representable. It uses Sunday 0
  in an M rule, supports last-week and the first four exact week-start
  indicators, and omits the transition time at 02:00. It converts
  STANDARD and UTC definitions into the appropriate pre-transition
  clock time. Unsupported input patterns return `None`.
- `format_apk_dst_timezone()` assembles explicit positive and negative
  offset transitions with the provided standard and daylight names
  (fallback names `STD` and `DST`). A daylight offset exactly one hour
  above the standard offset is implicit. Unrepresentable, missing
  transition direction, or overlong rules return `None`.

The formatter retains its original signed-time rendering, including the
negative sub-hour case: `apk_transition_time(-1800)` returns `0:30`.
It is not a general POSIX time normalizer. The caller supplies meaningful
offsets and transition rules.

```python
from awox import format_apk_fixed_timezone

rule = format_apk_fixed_timezone(3600)
assert rule == "UTC-1"
```

The library does not schedule periodic clock synchronization or
automatically adjust the time after power return.

## Configuration replies and light status

A positive `set_*` result reports a matching protocol acknowledgement. Send-only `write_*` operations return after the GATT write. Neither is equivalent to reading the current stored configuration. A negative acknowledgement does not establish that the submitted settings are absent. A missing reply leaves the result unconfirmed; delayed acknowledgements carry no transaction ID.

A valid disabled configuration is distinct from an unsuccessful read. With `Result[T]`, check `success` and inspect `response` for available data, including partial responses and device errors.

Use [configuration editing](#immutable-configuration-editing) to preserve fields not specified in an edit.

Light status reports the current light state rather than routine configuration or future execution. The device can change a routine's enabled flag or weekday mask without sending a corresponding configuration notification. Read the routine to retrieve its current settings.

See [Python API](PYTHON_API.md#uniform-results-for-device-requests) for common result and reply-window semantics, and [Command reference](COMMAND_REFERENCE.md) for method signatures.

### Single-part configuration access

Each schedule part has its own [reply window](PYTHON_API.md#explicit-response-tracking).
The default is 15 seconds; confirmed schedule setters accept at most 120 seconds
per part.

`write_timer()` and `write_program()` each send one 0x33 record and return
after the GATT write. A timer uses routine 2. `read_program()`,
`set_program()` and `write_program()` accept `slot=1` (routine 3, the default)
or `slot=2` (routine 4). When writing, the settings must match the selected
slot. Use `ScheduleWritePart.clock(4, ...)` to build new settings for slot 2,
or `ScheduleWritePart.from_read(result.response.start)` after a successful
read of that slot. Program results expose the requested `slot`.

`set_timer()` and `set_program()` each send one 0x33 record and return
`Result[ScheduleWriteResult]`.

### Paired configuration access

`set_nightlight()` and `set_dawn_simulator()` handle the
two-part sequence and normalize the outgoing part markers (0x10, 0x11).
**The second part is transmitted only after a 0x99 response to the first**.
`read_nightlight()` and `read_dawn_simulator()` read a valid first part before
asking for the second; a missing part is not interpreted as an empty setting.
The per-device schedule lock still spans the full operation. A two-part operation may therefore wait up to 30 seconds for replies
by default, in addition to queue and transport time.
For paired writes, `result.response.end_sent` indicates that the second GATT write completed,
even if its device reply was absent. `set_schedule_part()` exposes a single write for
callers who explicitly own their own flow.

See [Example 23](../examples/app_23_nightlight.py) and [Example 24](../examples/app_24_dawn_simulator.py).

## Immutable configuration editing

`ScheduleWritePart` and `PresenceWritePart` remain immutable byte-backed values.
Use `with_changes` with explicit keyword-only parameters. Omitted fields and unrelated bits remain unchanged.
No I/O occurs until a separate write call. Use `from_read` for existing records;
`timer`, `clock`, and `create` remain available for new records.

```python
settings = settings.with_changes(enabled=True, brightness_percent=50,
                                 temperature_kelvin=2700)
result = await lamp.set_timer(settings)
```

| Parameter | Schedule | Presence | Meaning |
| --- | --- | --- | --- |
| `enabled` | yes | yes | Enable bit |
| `weekdays_mask`, `repeat` | yes | yes | Seven day bits, Sunday first; independent repeat bit |
| `clock_time` | clock routines | no | `(hour, minute)` |
| `duration_minutes` | timer only | no | 1–1439 |
| `transition_minutes` | yes | no | Integer 0–63 minutes; 0 requests no transition |
| `never_off` | end routines 6/8 only | no | True writes the 31:63 marker and disables the end; False with a valid `clock_time` exits never-off mode |
| `random_enabled` | no | yes | Random bit |
| `slot_changes` | no | yes | Mapping of slot index 0–47 to bool; omitted slots preserved |
| `power_on`, `candle_enabled` | yes | yes | Independent light flag bits |
| `brightness_percent` | yes | yes | 0–100; explicit `None` encodes FF, omission preserves old byte |
| `temperature_kelvin`, `temperature_mired`, `temperature_percent` | yes | yes | Choose one temperature representation |
| `temperature_range_kelvin` | yes | yes | Optional bounds for percent only |
| `rgb`, `hs` | yes | yes | Choose one color representation; HS is degrees and saturation percent |
| `light_fields` | yes | yes | Explicit raw four-byte replacement, exclusive with individual light edits |

An explicit color/temperature edit selects the appropriate color/white mode;
other bits remain unchanged. Brightness or power-only edits preserve the existing
mode. Conflicting formats and invalid inputs are rejected.

### Inspecting native configuration values

These helpers are pure protocol operations; they perform no I/O or persistence.

| API | Meaning |
| --- | --- |
| `ScheduleWritePart.configuration_bytes`, `PresenceWritePart.configuration_bytes` | Original setting bytes excluding the final transfer-counter byte. Includes unknown bits and timer duration/remainder. Use `matches()` instead when applying readback tolerances. |
| `schedule_routine_ids(property_name, *, slot=1)` | Native routine IDs in request order: timer (2), program (3 or 4), nightlight (5, 6), dawn simulator (7, 8). Unknown names or invalid program slots raise ValueError. `slot` is keyword-only and applies only to program. |
| `SchedulePart.clock_time` | Valid decoded (hour, minute) in clock mode 1, otherwise None (including the never-off marker and errors). |

`configuration_bytes` is suitable for byte-exact configuration comparisons,
not application revision IDs or timer restoration decisions. The caller
remains responsible for identity, persistence, retry policy and selecting the
desired configuration.

### Comparing configuration readbacks

`ScheduleWritePart.matches(readback)` accepts a decoded `SchedulePart` or a
complete `ScheduleRead`. `PresenceWritePart.matches(readback)` accepts a
`PresenceRead`. Both return a boolean and perform no I/O. Use a readback from
the intended lamp immediately after writing, regardless of the write ACK:

```python
write = await lamp.set_timer(settings)
readback = await lamp.read_timer()
configuration_matches = readback.success and settings.matches(readback.response)
```

The ACK result remains unchanged. A match means that the observed settings
satisfy the comparison rules; it does not prove that the preceding write
caused the state or that a future light action will execute.

For paired routines, compare both submitted parts with the complete read:

```python
write = await lamp.set_nightlight(start, end)
readback = await lamp.read_nightlight()
configuration_matches = (
    readback.success
    and start.matches(readback.response)
    and end.matches(readback.response)
)
```

Passing a `SchedulePart` directly checks only that part; passing a
`ScheduleRead` requires the entire expected read to be complete and selects
its corresponding routine ID. A missing, negative or mismatched routine
response does not match. Compare `Result.success` separately when inspecting
read results; `matches()` accepts decoded responses, not `Result` objects.

The comparison is exact on native configuration bytes, including light fields,
unknown bits, enable flags and weekday masks, with these limited exceptions:

- Transfer counters are not configuration fields and are ignored.
- Timer writes force relative-time mode bits to zero. A disabled timer must
  report exactly the submitted duration. An enabled timer may report the
  submitted duration or one minute less, with a minimum reported value of
  one minute. The device may report exact multiples of 256 minutes with the
  low byte set to 1, so a submitted 256 minutes also accepts 257 for an
  enabled timer. An active readback with zero minutes does not match.
- Clock-mode programs (routine 3 or 4) may read back with clock-hour bit 6
  cleared if it was set in the submitted bytes. Unexpected setting of that
  bit and changes to other unknown bits are not accepted.

An occurrence or day rollover between writing and reading can change the
enable flag or weekdays and therefore produce a non-match. Delayed readbacks
or clock corrections may also produce a non-match. The helper does not retry,
normalize other settings, or interpret a change as successful execution.

### Schedule read and edit semantics

`SchedulePart.transition_minutes` is the decoded field and the field used for dataclass serialization. `SchedulePart.remaining_minutes` and `ScheduleRead.remaining_minutes` expose the device-reported duration/remainder for routine 2 only, even when the timer is disabled. `minutes` retains the generic raw duration interpretation. Check `enabled` (`start.enabled` on a complete `ScheduleRead`) separately: the value alone does not establish that a countdown is running, and an active timer's remaining time cannot reliably reconstruct its original configured duration.

For a complete nightlight or dawn read, `result.response.never_off` reports whether the end routine has time mode 1, the 31:63 marker and its enable bit cleared. The following edits are pure and only build bytes:

```python
read = result.response  # require read is not None and read.complete
start, end = read.write_parts_with_enabled(True)
end = end.with_changes(never_off=True)
# Send start/end with the matching lamp.set_nightlight or set_dawn_simulator.
# Restore a finite end explicitly; no invented default time:
end = end.with_changes(never_off=False, clock_time=(7, 0), enabled=True)
```

For a single complete timer/program read `write_parts_with_enabled` returns a one-element tuple. For paired reads it returns start and end, preserving the disabled end when the sentinel is present. An explicit `with_changes(enabled=True)` on an end with the marker is rejected unless a valid `clock_time` is supplied in the same edit. Raw reads and unrelated edits still preserve existing bytes, even if a device reports an enabled marker. The generic `with_changes` API remains byte-oriented; it does not shift weekday masks, schedule background actions or infer timing.

See [stored routine behavior](#shared-settings) for transition ranges, power actions and special values.
