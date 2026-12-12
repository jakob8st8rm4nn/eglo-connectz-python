# Model-specific protocol features

## PIR

`pir` owns SceneConfig, PirSettings and scene packing. 0x12 reads settings,
0x13 reads raw luminosity and 0x11 writes an addressless settings structure.
The raw luminosity byte is not a known lux unit. Scene-sequence durations use
the APK's quantization and fixed encoded field; no additional meaning is
inferred. Read/edit/write is not necessarily a byte-preserving firmware backup.
Replies lack an individual source address, so concurrent reads are ambiguous.

## Dual-zone

`lighting.dual_zone_*` emits the original special layout; zone and raw state
are explicit fields. The high-level `set_dual_zone_power()` accepts a
boolean `enabled` value. The frame builder also accepts raw state 2, whose
behavior is unspecified.

## Quiet Mode

AwoX HomeControl enables Quiet Mode for 30 seconds when the group controls open,
renews it every 10 seconds, and disables it when the group controls close.

When Quiet Mode expires or is explicitly disabled, the gateway can report its
current lamp status. Group commands and status requests remain available while
Quiet Mode is active.

`set_quiet_mode()` sends one command. With `enabled=True`, `parameter`
specifies the duration in seconds. Call the method again to renew the duration,
or pass `enabled=False` to end it early.

## Stored light settings and routines

See [Scheduled routines](ROUTINE_BEHAVIOR.md) for timer behavior, program slots,
paired schedules and presence windows.

Immediate color truncates APK float32 scaling; stored routine color rounds as
the separate APK encoder does. The two conversions are intentionally distinct.
Routine builders create explicit values, while from_read preserves unknown
fields where supported. A timer send normalizes only its transmitted time-mode
bits. Presence has its own layout and 48 half-hour slots.

Time programs use two independent slots. Slot 1 maps to routine 3 and slot 2
maps to routine 4. Each program call addresses one slot. See
[Example 22](../examples/app_22_program.py) for selecting, writing and reading
back one slot.

Nightlight uses routines 5/6 and dawn uses 7/8. Status 0x99 for routine 5 or 7 is the observed continuation condition.
`set_nightlight()` and `set_dawn_simulator()` send the second record only when
that condition is met. Single-step `set_schedule_part()` leaves continuation
to the caller. Routine response 0x33 is not interchangeable with presence
response 0x3B.

### Transitions and power state

| Parameter | Accepted range | Unit |
| --- | --- | --- |
| `transition_ms` | 0–6,553,500, in steps of 100 | Milliseconds |
| `transition_minutes` | 0–63 | Minutes |

Immediate lighting commands encode `transition_ms` in 100 ms units. Stored
schedule routines encode `transition_minutes` in a six-bit field. Zero requests
no transition. Presence routines have no transition field.

The timer executes its action when the countdown expires. A timer read can
report a duration even when disabled; check its enable bit separately. An
active countdown does not reliably reveal the originally configured duration.
A clock routine executes its action at its configured time. The dawn simulator starts the
transition at the configured start time, not before it. If the lamp is already
on, the transition starts from the current brightness and moves towards the
configured target brightness, upwards or downwards.

Power and brightness are separate settings. `set_power(False)` has no transition
parameter. For scheduled off actions, use `power_on=False` and
`transition_minutes=0`. Nightlight and dawn end routines can switch the light off
immediately even with a nonzero stored transition duration. Timer and program off actions report the
power-off state without changing the stored brightness. The raw transition
field remains available for schedule reads and writes. The library does not
simulate dimming before switching off.

### Brightness and special values

Native brightness accepts 1–255. Percentage brightness accepts 0–100; the
immediate percentage conversion uses the APK's 2–254 native scale. Stored
routine brightness uses percentage values directly. A brightness of 0% does
not imply `power_on=False`.

| Field | Special value | API meaning |
| --- | --- | --- |
| Stored routine brightness | `0xFF` | Encoded by `brightness_percent=None`; decoded brightness is `None`. |
| Stored white temperature | `0xFFFF` | Decoded white temperature is `None`; available in raw light fields. |
| Clock extra flag | Bit 6 (`0x40`) of the clock-hour byte | Exposed as `clock_extra_flag`; no assigned public function. |

The brightness and temperature special values do not encode a numeric light
setting. They do not specify a keep-current operation or a fixed target value
in the API. Raw reads and edits retain these fields unless explicitly replaced.
The device can normalize the clock extra bit to zero when storing a program.
Readback is the stored device state, not a guarantee of byte-for-byte persistence.

### Clock routine pairs

Nightlight and dawn each consist of independent start and end routines. Each
routine has its own enable bit, clock time, seven-bit weekday mask and repeat bit.
Sunday is bit 0 and Saturday is bit 6. With `repeat=False`, execution clears
the corresponding weekday bit; when no weekdays remain, the routine is disabled.
Start and end routines do not track whether the other routine has executed.
An end routine can therefore execute before the next start after activation,
including when weekly repetition is disabled.

For a window crossing midnight, use `schedule_end_weekdays_mask()` to rotate
the end mask forward one day. Equal start and end times configure both routines
for the same minute; they do not represent a 24-hour window. The helper does
not impose an execution order or modify the repeat and enable bits.

For a window without automatic switch-off, configure the end routine with
`never_off=True`: time mode 1, hour 31, minute 63, and `enabled=False`.
`with_changes(never_off=True)` builds this combination. Use an explicit valid
`clock_time` to return to a finite end, and set `enabled` as required. An explicit enable edit while retaining the marker is rejected.

See [schedule read and edit semantics](PYTHON_API.md#schedule-read-and-edit-semantics)
and [weekday masks](PYTHON_API.md#weekday-masks-for-paired-clock-schedules)
for the public API.

## Native scenes and power-cut settings

`save_scene(index)` stores the current light state in a numbered slot (0–255),
replacing its contents. `recall_scene(index)` applies that slot. The library
offers no operation to read a slot or list occupied slots.

The power-cut configuration selects what the lamp does when power returns.
`read_power_cut_mode()` reads this separate setting. Use `set_power_cut_mode()`
to select `on`, `previous` or `scene`. The `scene` mode takes its own encoded
light settings.

See [Example 17](../examples/app_17_scenes.py) and
[Example 18](../examples/app_18_power_cut_mode.py).

## Mesh groups

`read_mesh_groups()` reads a lamp's membership list. Use a direct connection
when reading the list for a backup or an edit. `set_mesh_groups()` replaces the
entire list, so include all memberships you want to keep. Use `mesh.group(address)`
to address light commands to that group.

See [Example 15](../examples/app_15_mesh_groups.py).

## Time

`clock.build_time` (0x30) and `build_time_with_timezone` (0x29) require explicit
timestamps and offsets/rules. They acquire no current clock implicitly.
`timezone_rule` formats explicit APK-style rule values, not a complete Android
IANA/ICU database. Example 20 uses one timestamp and starts 0x30 about 250 ms
after starting 0x29. It demonstrates the app's branch for MTU 43 or higher.
The example requires that MTU and does not implement automatic fallback or
retries. The app sends only 0x30 below that threshold.
