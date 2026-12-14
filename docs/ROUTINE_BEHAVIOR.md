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

- [Shared settings](#shared-settings)
- [Presence simulation](#presence-simulation)
- [Timer](#timer)
- [Time programs](#time-programs)
- [Nightlight and dawn simulator](#nightlight-and-dawn-simulator)
- [Device time and power interruptions](#device-time-and-power-interruptions)
- [Configuration replies and light status](#configuration-replies-and-light-status)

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

The stored brightness and temperature sentinels (`0xFF` and `0xFFFF`) can retain the current setting or produce a device-selected value, depending on the routine and action. Preserve them when editing unrelated fields.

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

Weekday masks belong to individual entries, not to the window as a whole. If the end time is earlier than the start time, select the following calendar day for the end. `schedule_end_weekdays_mask()` calculates this rotation without changing the enable or repeat settings.

| Start | End | Start days | End days |
| --- | --- | --- | --- |
| 22:00 | 23:00 | Monday | Monday |
| 22:00 | 06:00 | Monday | Tuesday |
| 22:00 | 06:00 | Monday, Wednesday | Tuesday, Thursday |
| 23:00 | 01:00 | Saturday | Sunday |

Configure both entries explicitly. Equal start and end times leave the mask unchanged and can trigger both actions in the same minute. No execution order is guaranteed.

### Never-off behavior

For a start without an automatic off time, use `end.with_changes(never_off=True)`. This disables the end and stores the reserved time marker `31:63`. To enable that end again, supply a valid `clock_time` in the enable edit.

### Paired configuration access

The paired setters wait for the start's continuation response (`0x99`) before sending the end. Use the paired read to inspect both entries. A missing end response leaves the result incomplete; one part of the configuration can already have changed.

See [Example 23](../examples/app_23_nightlight.py) and [Example 24](../examples/app_24_dawn_simulator.py).

## Device time and power interruptions

Clock-based routines use local device time. The library exposes time writes with a UTC offset or explicit timezone rule, but no clock read operation. GATT completion and clock acknowledgements do not independently establish the lamp's current time. See [the clock API](PYTHON_API.md#ack-waiting-convenience-methods) for the available writes.

After power return, stored configuration, routine activation, usable device time and light action execution are distinct. The lamp's power-cut mode can determine the initial light state independently of scheduled actions. Retention of a routine's configuration does not guarantee that occurrences missed during the interruption will be executed.

## Configuration replies and light status

A positive `set_*` result reports a matching protocol acknowledgement. Send-only `write_*` operations return after the GATT write. Neither is equivalent to reading the current stored configuration. A negative acknowledgement does not establish that the submitted settings are absent. A missing reply leaves the result unconfirmed; delayed acknowledgements carry no transaction ID.

A valid disabled configuration is distinct from an unsuccessful read. With `Result[T]`, check `success` and inspect `response` for available data, including partial responses and device errors.

Use `from_read()` and `with_changes()` to preserve fields not specified in an edit. The device can normalize stored values, such as clearing the extra bit in the hour field of a time program.

Light status reports the current light state rather than routine configuration or future execution. The device can change a routine's enabled flag or weekday mask without sending a corresponding configuration notification. Read the routine to retrieve its current settings.

See [Python API](PYTHON_API.md#immutable-configuration-editing) for configuration editing, [comparing configuration readbacks](PYTHON_API.md#comparing-configuration-readbacks) for `matches()`, and [Command reference](COMMAND_REFERENCE.md) for method signatures.
