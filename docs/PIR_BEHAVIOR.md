# PIR configuration and luminosity

The `pir` codec represents device-controlled motion and nightlight actions.
These are sensor settings, not the scheduled nightlight routines of a lamp.
See [Provisioning](PROVISIONING.md) for the single group address field in
the EPIR-Zm provisioning profile and direct-device setup.

## Requests and replies

All three commands use query framing (see [Protocol format](PROTOCOL_FORMAT.md)).
In the following tables, the opcode precedes the payload and LE16 denotes a
two-byte little-endian address.

| Operation | Query data | Response |
| --- | --- | --- |
| `read_pir_settings(destination)` | `12 address_LE16` | `12` followed by nine settings bytes |
| `read_pir_luminosity_raw(destination)` | `13 address_LE16` | `13` followed by the raw luminosity byte |
| `set_pir_settings(settings)` | `11` followed by nine settings bytes | No tracked acknowledgement |

The session exposes all three operations. A `Lamp` target object also exposes the two
addressed reads; the settings write is deliberately session-level because its
payload has no destination. Use a direct connection to the intended PIR for
configuration access. The addressing of the reads does not supply a source
address in their replies. Neither response has a transaction identifier;
the session serializes waits for each of these response opcodes, including
waits for different destinations. Unrelated or delayed replies remain
possible.

The reads return `Result[PirSettings]` and `Result[int]` respectively, with
the standard per-request reply window (default 15 seconds). Check
`success` before using `response`. The luminosity value is a raw unsigned
byte, not a lux measurement. The configuration threshold is a different field
and cannot be converted to measured luminosity by this API. The write returns
after the GATT write; it neither waits for an acknowledgement nor automatically
reads back the settings.

## Settings layout

`PirSettings` is an immutable configuration. The nine-byte structure is
shared by the settings response and the settings write. Offsets below start
at the first settings byte, not the opcode.

| Offset | Bits | Field |
| ---: | --- | --- |
| 0 | 0–1 | Nightlight scene mode |
| 0 | 2–3 | Motion scene mode |
| 0 | 4–7 | `sensitivity`, 0–15 |
| 1 | 0–7 | `timeout`, raw byte 0–255 |
| 2–4 | All | Nightlight scene |
| 5–7 | All | Motion scene |
| 8 | 0 | `motion_enabled` |
| 8 | 1 | `nightlight_enabled` |
| 8 | 2–4 | `luminosity_threshold`, 0–7 |
| 8 | 5–7 | `reserved_flags_raw`, masked with `0xE0` |

The enable flags are independent. The timeout, sensitivity and threshold
fields are exposed in their encoded units; the library does not assign
physical time, sensitivity or illumination scales to them. The reserved flag
bits are retained without assigning a function to them.

## Packed light scenes

`SceneConfig` describes one three-byte scene. Brightness and white
temperature use integer percentages; HSV saturation is a fraction, not the
percentage used by immediate lighting methods. The percentage encoders clamp
to the encoded range. White and colored scenes use different brightness
scales.

| Mode | Light action | Byte 0 | Byte 1 | Byte 2 |
| ---: | --- | --- | --- | --- |
| 0 | White | Brightness scaled to 1–127 | Temperature scaled to 0–127 | 0 |
| 1 | HSV | Brightness scaled to 10–100 | Saturation 0–100 in bits 0–6; hue bit 0 in bit 7 | Remaining hue bits |
| 2 | Sequence | Brightness scaled to 10–100 | Preset in bits 0–3; low four fade-step bits in bits 4–7 | High fade-step bit in bit 0; color duration in bits 1–7 |

In mode 1, hue is supplied in degrees from 0 (inclusive) to 360 (exclusive).
The encoder truncates the float32 hue and the float32 saturation scaled by
100. The PIR white decoder masks the high bit of both white value bytes.
The general `decode_scene()` helper can also decode without that mask.

Mode 2 uses these preset values:

| `sequence_preset` | Encoded nibble |
| ---: | ---: |
| 1 | 1 |
| 4 | 2 |
| 2 | 3 |
| 6 | 4 |
| 3 | 5 |
| 5 | 6 |

Other integer presets encode as zero; unmapped nibbles decode as preset 12.
The accepted `sequence_fade_duration` range is 0–3199, truncated to steps
of 100. `sequence_color_duration` is decoded in steps of 100 but is ignored
by the encoder, which always writes 80 (8000 in the decoded field).
No physical duration unit is assigned to these two values.

`encode_scene(schedule=True)` accepts only modes 0 and 1. This helper's
three-byte format is not interchangeable with the four-byte light settings
of [scheduled routines](ROUTINE_BEHAVIOR.md) or
[power-cut scenes](LIGHTING_BEHAVIOR.md#power-cut-configuration).
An unrecognized scene mode decodes with its original mode and brightness
`-1`; the other fields are placeholders, and encoding that mode is rejected.

## Editing and readback

`PirSettings.decode()` retains the original nine bytes in `raw_settings`.
This field is excluded from equality and is `None` on new or edited
instances. To edit a known configuration, use `dataclasses.replace()`;
unchanged fields, including reserved flags, remain in the edited instance.
The encoder uses the current field values, not `raw_settings`. Because
decoding, quantization and sequence encoding can lose information, a full
read/edit/write is not necessarily a byte-preserving backup and restore.

In an already connected, directly addressed sensor context:

```python
from dataclasses import replace

result = await mesh.read_pir_settings(mesh_id)
if result.success and result.response is not None:
    updated = replace(result.response, motion_enabled=True)
    await mesh.set_pir_settings(updated)
    readback = await mesh.read_pir_settings(mesh_id)
    print(readback.success and updated.matches(readback.response))
```

`PirSettings.matches(readback)` compares the nine encoded bytes of the
requested settings to the readback's original bytes, without re-encoding the
readback. A missing or edited readback, or an unencodable requested configuration, does not match.
This is a pure comparison, not device identification, causation or proof of
future motion-triggered execution.

## Scope

The library provides the configuration codec, direct write and addressed
reads. It does not expose a motion-event stream, a lux conversion, automatic
PIR configuration during provisioning or a simulation of sensor-triggered
light actions. See the [PIR model descriptor](DEVICE_FEATURES.md#pir-model-descriptor)
for model metadata. See
[Example 19](../examples/app_19_pir_sensor.py) and the
[Command reference](COMMAND_REFERENCE.md) for the public operations.
