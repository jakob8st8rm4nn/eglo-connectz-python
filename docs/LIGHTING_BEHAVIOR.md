# Lighting behavior and stored light states

Immediate lighting commands, native scene slots and power-cut settings are
separate protocol operations. Scheduled routines have their own storage and
execution rules; see [Scheduled routines](ROUTINE_BEHAVIOR.md). PIR actions
use a different [packed scene format](PIR_BEHAVIOR.md#packed-light-scenes).

## Immediate lighting

Power, brightness, white temperature, color and effects are independent
commands. The typed setters send one command each and return after the
GATT write. They do not automatically add power commands, wait for a light
status, or introduce a delay between commands. Use the appropriate
[session target](PYTHON_API.md#session-and-targets) for an individual lamp,
group or broadcast. A group destination does not add a per-member ACK.

### Value ranges

| Setting | Accepted input |
| --- | --- |
| Power | Boolean |
| Brightness percentage | Integer 0–100; encoded to native levels 2–254 |
| Native brightness | Integer 1–255 |
| White temperature | Integer 153–454 mired |
| Kelvin | Integer 2200–6557 K within the mired conversion range |
| Warmth percentage | Integer 0–100 (cold to warm) |
| Hue and saturation | Finite hue 0–360 degrees and saturation 0–100 percent |
| Native hue and saturation | Integer hue 0–254 and saturation 0–255 |
| RGB | Three integer channels, 0–255 |

Native brightness 1 and percentage brightness 0 are light levels, not an
off action. The percentage conversion uses half-up rounding.
RGB and HS commands specify color separately from brightness; even an RGB
value of black is not a request to switch off.

The legacy `lighting.set()` brightness and white-temperature percentage
properties clamp integer inputs outside 0–100. The typed setters reject
such inputs. Prefer the typed interface for explicit validation.

### Temperature and color conversion

The default warmth scale runs from 153 mired at 0% to 454 mired at 100%.
`*_color_temperature_kelvin()` uses `mired_from_kelvin()`, including the
boundary conversion of 2200 K to 454 mired. For a different display range
use `temperature_range_kelvin=(warmest_kelvin, coldest_kelvin)`, for example
`(2700, 6500)`. Both bounds must map into the native range, and span distinct
mired values in the correct order. Conversion is linear in mired, not Kelvin.
The library does not automatically select model-specific limits.

The pure helpers `mired_from_percent()` and `percent_from_mired()` use the
same optional range. For a valid native mired value, the inverse clips to the chosen display range and is quantized.
The same input range applies to immediate and Dual-Zone commands,
`routine_white_settings()` and `power_cut_white_scene()`.

`hs_to_native()` returns the native pair used by the typed immediate HS
commands. Hue 360° encodes as 254. Immediate and power-cut color conversions
truncate float32 scaling; routine color uses its separate rounding rules.
The status and stored light APIs expose hue/saturation and RGB
representations; advertisement hue follows its own [decoding rules](ADVERTISEMENT_API.md#light-state-blocks).

`decode_light_settings(raw)` decodes four native configuration bytes and
retains them in a `LightSettings` instance. For a restricted display range,
use the same bounds in both directions:

```python
await lamp.set_color_temperature_percent(
    50, temperature_range_kelvin=(2700, 6500)
)
warmth = light_settings.get_temperature_percent(
    temperature_range_kelvin=(2700, 6500)
)
reported = lamp_status.get_color_temperature_percent(
    temperature_range_kelvin=(2700, 6500)
)
```

Missing or invalid white values return `None`. Without custom bounds the
methods equal the corresponding percent properties. Do not convert an
untouched native field to percent and back during editing; preserve its
bytes or use the exact native mired value.

### Transitions and wire layout

Ordinary setters with `transition_ms` accept multiples of 100 ms between
0 and 6,553,500 ms, default 200 ms. Zero requests an immediate change.
The upper limit is the two-byte encoding capacity, not a guarantee of
actual device timing. Power has no transition field.

The following control opcodes are in **transmission order**, not the
reversed command argument used by `frames.control()`. The common frame
fields are described in [Protocol format](PROTOCOL_FORMAT.md).
`T` is the requested duration in 100 ms units, encoded LE16.

| Operation | Control opcode | Payload |
| --- | --- | --- |
| Power | `06 00` | `state` (0 or 1) |
| Brightness | `08 00` | `04 level T 00 00 00` |
| White temperature | `00 03` | `0A mired_LE16 T` |
| Color | `00 03` | `06 hue saturation T` |
| Candle effect | `08 00` | `10 enabled 01` |
| Color cycle | `00 03` | `41 01 00 0C` (start) or `47 00 00 00` (stop) |

Live candle and color cycle state is separate from stored routine flags.
Use [status queries](PYTHON_API.md#status-queries) for current light
observations; send completion alone is not confirmation of the light state.

## Dual-Zone lighting

The dedicated Dual-Zone methods use control opcode `52 FF` and an explicit
zone. Typed zone selectors are integers 0 and 1. The raw frame builders
accept a zone byte; the raw power builder accepts states 0, 1 and 2, of
which state 2 has no assigned high-level function. The typed power method
uses a boolean. Known Dual-Zone descriptors include RGB on zone 0 and
power, brightness and white temperature on both zones; see
[Model metadata](DEVICE_FEATURES.md#model-metadata). The setters do not negotiate
capabilities or automatically restrict commands based on a descriptor.

| Operation | Payload |
| --- | --- |
| Power | `state zone` |
| Brightness | `10 zone level 00 02` |
| Color | `20 zone hue saturation 00 02` |
| White temperature | `21 zone mired_LE16 00 02` |

The final `00 02` bytes are fixed by these builders. There is no adjustable
`transition_ms` on the Dual-Zone API. Raw status zones and the library's
logical zone mapping are described in [Advertisement and status decoding](ADVERTISEMENT_API.md#connected-mesh-status).

## Quiet Mode

`set_quiet_mode(destination, action=..., enabled=..., parameter=30)`
sends query data `40 action address_LE16 enabled parameter`.
Action 1 selects the group context and action 2 the home context. The
parameter is a raw byte (0–255); the usual parameter 30 requests a 30-second enable period.

A caller that wants to maintain Quiet Mode can explicitly request a
30-second interval, renew it every 10 seconds and disable it when group
control is finished. These are separate calls, not an automatic session
sequence. The library sends only the requested operation, with no background
renewal, automatic disable or assumed local expiration timer. Group commands and status requests remain
available while Quiet Mode is active. The gateway can report its current
lamp state when Quiet Mode expires or is disabled. A received quiet result
code is exposed in its signed-byte representation as `last_quiet_result_code`; it is not an implicit ACK wait
by `set_quiet_mode()`.

## Native scenes

`save_scene(index)` stores the current light state in a numbered slot,
replacing its contents. `recall_scene(index)` applies that slot. Both use
control opcode `05 00` and the payload `04 00 00 index` (save) or
`05 00 00 index` (recall). The accepted index range 0–255 is the encoded
field range, not a claim that every device supports 256 scene slots.
Neither operation waits for a device ACK. There is no command to read a
slot or list occupied slots in this API.

See [Example 17](../examples/app_17_scenes.py).

## Power-cut configuration

Power-cut configuration controls what happens when electrical power returns.
It is independent of native scene slots and scheduled actions.

| Mode | Code | Setting |
| --- | ---: | --- |
| `on` | 0 | Switch the lamp on |
| `previous` | 1 | Restore previous light state |
| `scene` | 2 | Apply a separate four-byte stored light setting |

The read query is `43 address_LE16`. Its response is `43 address_LE16
scene[4] mode`. The write query is `42 address_LE16 scene[4] mode`. Modes
`on` and `previous` omit the scene argument and encode four zero bytes.
Mode `scene` requires four bytes in one of these layouts:

| Scene | Four bytes |
| --- | --- |
| White | `01 brightness_percent mired_LE16` |
| Color | `03 brightness_percent hue saturation` |

Brightness is an integer 0–100, and no routine `0xFF` sentinel is accepted
as a newly encoded brightness. `is_valid_power_cut_scene(scene)` checks the same four-byte layout and
mode flag (01/03) as the encoder, not every remaining byte. Unknown
setting bytes can be preserved; this check does not establish that a scene
is stored. Use `power_cut_white_scene()`,
`power_cut_color_scene()` or `power_cut_hs_scene()` to build these values.

A `0x42` reply contains an address and status byte after the opcode.
Status `0x00` is success, `0x01` general failure and `0x94` device-reported
timeout. Other codes are retained as raw status codes with unknown status
names. `write_power_cut_mode()` is send-only; `set_power_cut_mode()`
waits for the addressed reply. It does not read back the configuration
automatically. Read with `read_power_cut_mode()` and check its result
separately. A positive ACK is not proof of the next power-cycle outcome.

### Editing and comparing stored scenes

`PowerCutConfiguration` retains the original mode code and scene bytes,
including inactive or unknown settings. Unknown mode codes have
`mode=None`. `scene_settings` decodes only an active known white or color
scene, while `scene_kind` represents the active mode's white/color selector.

`power_cut_scene_with_changes()` is a pure editor returning a four-byte
scene. It preserves untouched fields and accepts brightness and one
temperature or color representation, with the same conversion rules as
the builders. Explicit temperature/color selects white/color mode.
Unknown scene layouts are rejected. This editor is not a routine editor;
new edits accept neither power/candle flags nor routine sentinels.

```python
from awox import power_cut_scene_with_changes

result = await lamp.read_power_cut_mode()
if result.success and result.response is not None:
    config = result.response
    if config.scene_settings is not None:
        scene = power_cut_scene_with_changes(
            config.scene_bytes, brightness_percent=50
        )
        write = await lamp.set_power_cut_mode("scene", scene)
        readback = await lamp.read_power_cut_mode()
        matches = (readback.success and readback.response is not None
                   and readback.response.matches("scene", scene))
        print(write.success, matches)
```

`PowerCutConfiguration.matches(mode, scene=None)` compares only the mode
for `on` and `previous`, and also the exact four bytes for `scene`.
Unknown modes and invalid comparison arguments do not match. A match is a
comparison of the stored fields, not proof of device identity, causation,
or the next power-cycle outcome.

See [Example 18](../examples/app_18_power_cut_mode.py) and the
[Command reference](COMMAND_REFERENCE.md).
