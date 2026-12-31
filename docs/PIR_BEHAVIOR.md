# PIR configuration and luminosity

The `pir` codec represents device-controlled motion and nightlight actions.
These are sensor settings, not the scheduled nightlight routines of a lamp.
See [Provisioning](PROVISIONING.md) for the single group address field in
the EPIR-Zm provisioning profile and direct-device setup.

## Model and evidence scope

The registered connect.z profile is `EPIR-Zm` (descriptor code `0x2058`,
manufacturer model bytes `58 20`). `EPIR_Zm` is another spelling in the
firmware assets, not a second model. The older `EPIRm` (0x0058) belongs to
a different BLE-Mesh family and is not supported by this connect.z profile.
Similar APK property names do not establish wire compatibility.

The model-specific findings on this page refer to AwoX Home Control APK
1.14.12 and EPIR-Zm HW 4.64 / FW 3.0.2_1610. See
[static evidence and outstanding hardware checks](#static-evidence-and-outstanding-hardware-checks).
The APK codec, firmware-derived interpretation, and actual radio/device
behavior are separate evidence levels. The last remains unverified for PIR.

## Requests and replies

All commands below use query framing (see [Protocol format](PROTOCOL_FORMAT.md)).
In the following tables, the opcode precedes the payload and LE16 denotes a
two-byte little-endian address.

| Operation | Query data | Response |
| --- | --- | --- |
| `read_pir_settings(destination)` | `12 address_LE16` | `12` followed by nine settings bytes |
| `read_pir_luminosity_raw(destination)` | `13 address_LE16` | `13` followed by the raw luminosity byte |
| `set_pir_settings(settings)` | `11` followed by nine settings bytes | No tracked acknowledgement |
| `read_pir_target_group()` | `10` | Candidate: `10 group_LE16` |
| `set_pir_target_group(group_address)` | `0F group_LE16` | No tracked acknowledgement |

The session exposes each operation separately. A `Lamp` target object also
exposes the two addressed reads for API compatibility; this does not make
an ordinary lamp a PIR or a supported PIR gateway. The addressless
settings write and the two local target-group operations are session-level.
Use an authenticated direct connection to the intended PIR for these calls.
The APK includes a manually enabled smartphone mode for sensor access;
its timeout and availability behavior have not been verified on hardware.
The caller selects and manages the connection. The library does not enter
or extend this mode automatically.

The 0x12/0x13 requests carry a destination but their replies have neither
a source address nor a transaction identifier. The local 0x10 response
also lacks both. The session serializes waits sharing each response opcode.
It cannot establish reply origin or rule out a late response from an earlier
request after its reply window expired. A direct, correctly identified
connection and application-controlled sequencing are necessary; a byte
match alone cannot establish response freshness. There is no library lock
spanning a PIR write plus a separate readback.

The settings, luminosity and target-group reads return `Result[PirSettings]`,
`Result[int]` and `Result[int]` respectively. Their reply timeout defaults to
15 seconds and is configurable per request. The deadline runs from completion
of the GATT write; `Result.response_time` is 0 for a matching notification
captured during the write. A timeout produces an unsuccessful result; transport
and validation errors can raise. A successful decode of raw data (including
zero) does not validate its physical meaning or a group allocation. Check
`result.success`, not the truthiness of `result.response`.

The write operations return `None` after one `response=True` GATT write;
they do not track a separate device ACK or automatically read back. A GATT
confirmation alone does not establish that a configuration was stored. A
failed or cancelled write may also have reached the device. The caller owns
verification, recovery and the choice of timeout, not the library.

### Direct access versus lamp gateways

The EPIR-Zm 0x13 handler reads a local stored sensor byte. In the 21 Modern
Mesh lamp firmware images (3.0.2) from the same APK, the Format-2 dispatcher
entry for opcode 0x13 instead selects the default error path (status 0x82),
not a mesh-forwarding path. The destination field alone is therefore not
a supported mechanism for reading the PIR luminosity through a lamp.
The known BLE control and query paths also do not establish a general
bridge for native Zigbee sensor attributes. These findings are scoped to
the examined firmware; the library does not attempt a gateway fallback.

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

The enable flags are independent. In the examined firmware the motion
path can run while nightlight is enabled; when the motion timer expires,
the firmware returns to the nightlight if its runtime state and enable bit
are active, otherwise it takes the off path. Do not equate stored enable
bits with the current runtime state of the sensor or its receiving lamps.

Timeout, sensitivity and threshold remain exposed in their encoded units,
without imposing the APK UI bounds. The APK sliders use narrower ranges
(sensitivity 0–4, threshold 0–5, duration 20–600 s); the firmware forwards the
full sensitivity and threshold fields. The physical response to every value
is not established. A separate duration codec is described below.

The upper three C8 bits have no assigned meaning in the examined paths.
Preserve them on edits of existing data. The APK encoder initializes a new
nine-byte buffer to zero and sets only the known C8 bits. This is evidence
for a zero-initialized complete replacement (not a universal factory default).
The firmware initialization path sets sensitivity 5, threshold 3, motion on,
nightlight off, raw duration 2, white modes, nominal raw brightness 63/127
and raw temperature 117 for night/motion. Stored values can override these;
this is not a complete or hardware-confirmed factory configuration.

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
This field is excluded from equality and is None on new/edited instances.
The original typed `PirSettings.encode()` creates the APK representation,
not a byte-exact round trip. For example, APK-decoded percentages can lose
resolution and sequence re-encoding normalizes color duration.

`PirWritePart` is the pure nine-byte write container corresponding to this
protocol, analogous to `ScheduleWritePart` and `PresenceWritePart`.
`PirWritePart.from_read(reading)` copies the original nine bytes.
`with_changes()` edits specified settings bits and keeps all omitted
bytes and bitfields, including reserved bits and unknown modes.
It accepts raw duration (0..255), sensitivity (0..15), threshold (0..7)
and the two independent Boolean enable flags. Supply `motion` or
`nightlight` as a full `SceneConfig` only for intentional scene replacement;
this uses the original APK encoder.

### Raw scene decoding

`PirSceneFields(mode, fields)` is an immutable view of the three original
scene bytes. `PirSettings.nightlight_wire` / `motion_wire` expose this view
only if the object came from an actual byte decode; constructed or
dataclass-replaced settings return None. `PirWritePart.nightlight_wire` /
`motion_wire` expose the same view of the exact pending write bytes.
Each view retains `mode` and the complete original `fields`.

| Property | White (0) | RGB (1) | APK sequence (2) | Unknown (3) |
| --- | --- | --- | --- | --- |
| `brightness_raw` | byte 0 bits 0–6 | byte 0 bits 0–6 | byte 0 | None |
| `temperature_raw` | byte 1 (all 8 bits) | None | None | None |
| `hue_raw` | None | byte 1 bit 7 + byte 2 shifted left one | None | None |
| `saturation_raw` | None | byte 1 bits 0–6 | None | None |
| `sequence_preset_raw` | None | None | byte 1 bits 0–3 | None |
| `sequence_fade_steps_raw` | None | None | byte 1 high nibble + byte 2 bit 0 as bit 4 | None |
| `sequence_color_duration_raw` | None | None | byte 2 bits 1–7 | None |

The white/RGB field interpretation follows the examined EPIR-Zm firmware;
the sequence layout is from the generic APK codec. These are stored codes,
not effective lamp state, UI percentages or a device capability check.
In particular the high temperature bit must not be masked, and the original
brightness high bit is preserved in `fields`. The legacy `SceneConfig`
continues using APK decoding (including its masking and slider conversions).
No change is made to the shared scene codec used by other device families.

### Raw scene editing

For an existing scene, the pure `pir_scene_with_changes(mode, scene_fields,
**fields)` edits explicitly named wire fields. Use `nightlight_fields` /
`motion_fields` from the byte-exact write part; pass the returned bytes into
`with_changes()`. For a raw scene replacement, optionally supply the
corresponding 2-bit `nightlight_mode` or `motion_mode` along with all three
raw scene bytes. This API represents wire fields, not actual scene
capabilities of a particular sensor.

- For white/RGB brightness, the firmware masks the seven low bits; preserve
  the high bit when editing `brightness_raw` (0..127). Generic sequence
  mode has a full brightness byte (0..255).
- In white mode, the firmware accesses the full temperature byte. A
  `temperature_raw` change writes that full byte (0..255), not a masked or
  inferred value. Its regular nominal temperature conversion uses 0..127.
- RGB `hue_raw` (0..511) and `saturation_raw` (0..127) edit only their packed
  fields. Raw representability does not imply a corresponding physical color
  or working independent saturation.
- The generic APK sequence fields can also be edited as raw encoded
  preset (0..15), fade steps (0..31) and color duration (0..127).
  This does not imply that EPIR-Zm executes sequence mode.
- Unknown modes can be preserved or explicitly written as opaque bytes;
  no field meanings are invented for them.

For example, the following code edits a read configuration in memory only:

```python
from awox import PirWritePart, pir_timeout_raw, pir_scene_with_changes
from awox import epir_zm_temperature_raw

part = PirWritePart.from_read(reading)
edited = part.with_changes(
    sensitivity=8,
    luminosity_threshold=4,
    timeout=pir_timeout_raw(120),
)
# Example: change temperature only if the existing motion scene is white.
scene = edited.motion_wire
if scene.mode == 0:
    white = pir_scene_with_changes(scene.mode, scene.fields,
                                   temperature_raw=epir_zm_temperature_raw(250))
    edited = edited.with_changes(motion_fields=white)
```

### Constructing a complete configuration

If there is no original byte block and the application deliberately chooses
all settings, the existing encoders also support a new fully defined block.
For example, the following values are illustrative (not device defaults).
Start with a zeroed block and use the raw scene codecs for the firmware's
nominal units, rather than duplicating bit offsets or passing a nominal
brightness to the legacy APK slider codec:

```python
from awox import (
    PirWritePart, pir_scene_with_changes, pir_timeout_raw,
    epir_zm_brightness_raw, epir_zm_temperature_raw,
)

night = pir_scene_with_changes(
    0, bytes(3), brightness_raw=epir_zm_brightness_raw(0, 20),
    temperature_raw=epir_zm_temperature_raw(370),
)
motion = pir_scene_with_changes(
    1, bytes(3), brightness_raw=epir_zm_brightness_raw(1, 60),
    hue_raw=120, saturation_raw=100,
)
part = PirWritePart(bytes(9)).with_changes(
    sensitivity=5, timeout=pir_timeout_raw(120),
    motion_enabled=True, nightlight_enabled=False, luminosity_threshold=3,
    nightlight_mode=0, nightlight_fields=night,
    motion_mode=1, motion_fields=motion,
)
```

This produces nine bytes, including values for the disabled mode and zero
unclassified flags. It performs no I/O. It is not a patch of the device's
unknown configuration. Sending it would replace all nine bytes. Whether
to permit such an overwrite, choose original or new settings, or reject an
outdated baseline is entirely an application decision.

The caller may submit either `PirWritePart` or `PirSettings` to
`await mesh.set_pir_settings(...)`. The former sends exactly its nine
bytes; the latter preserves the original 1.7.0 APK encoder behavior.
`read_pir_settings(destination)` and `set_pir_settings(settings)` are
separate commands: no implicit read, write, comparison, retry, or readback.
Selecting the direct connection, deciding which fields to edit and whether
or when to read back are application responsibilities.

### Comparing configuration readbacks

`PirWritePart.matches(readback: PirSettings | None) -> bool` compares all nine
pending write bytes (`PirWritePart.settings`) with the original decoded
`PirSettings.raw_settings`. It includes every stored bit, even unclassified
or reserved fields, opaque scene modes and disabled modes' settings. The
examined EPIR-Zm settings layout has no documented transfer counter or
running countdown field to exclude. No rounding, masks or tolerance are used.
A missing, non-`PirSettings`, newly constructed or edited readback without
original bytes returns False. Neither object is modified.

The original `PirSettings.matches()` API remains unchanged for existing
callers: it compares its APK-encoded write against the original readback.
Use `PirWritePart.matches()` when submitting byte-exact writes; it never
re-encodes either operand and therefore preserves distinctions that may be
lost in the APK-decoded values.

For example, the application may explicitly issue a write followed by a read
on its authenticated direct PIR connection and compare the result:

```python
await mesh.set_pir_settings(edited)
readback = await mesh.read_pir_settings(destination)
matched = readback.success and edited.matches(readback.response)
```

These are independent calls. The comparison performs no I/O, checks no ACK,
and cannot establish device identity, read freshness, physical behavior or
persistence across power loss. Ensure a successful fresh read from the intended
device before comparing. The application chooses when to call the functions,
the reply timeout, and the behavior after an unsuccessful or missing match.
There is no automatic readback, retry, or new session policy.

## Firmware-derived units: EPIR-Zm

The following static findings refer to model code 0x2058, HW 4.64 /
FW 3.0.2_1610 and APK 1.14.12. They have not been verified on hardware;
the library does not auto-select or verify a device firmware profile.
The separate pure conversion functions never modify existing raw reads.

| Function | Protocol interpretation |
| --- | --- |
| `pir_timeout_seconds(raw)` | Nominal local timer seconds, raw 1..255 × 10; raw 0 returns None because its complete semantics are unresolved |
| `pir_timeout_raw(seconds)` | 10..2550 seconds, exact 10-second steps, no silent rounding; raw 0 remains writable through the raw codec |
| `epir_zm_temperature_mired(raw)` | Reconstructed nominal emitted ZCL mired value for regular white temperature raw 0..127, from 153 to 454 |
| `epir_zm_temperature_raw(mired)` | Closest regular firmware code, 153..454 mired |
| `epir_zm_brightness_percent(mode, raw)` | Nominal emitted level in the regular white (raw 1..127) / RGB (raw 10..100) scales; None outside these regular ranges |
| `epir_zm_brightness_raw(mode, percent)` | Regular nominal level to raw code; white 1..100%, RGB 10..100%; use the raw codec for other representable values |
| `epir_zm_illuminance_zcl(raw)` | Firmware's exact 16-bit ZCL lookup value; 0xFFFF for unsupported raw codes |

These regular conversion ranges do not reduce the raw protocol
field widths. The firmware forwards all 16 sensitivity and eight threshold
codes to the internal sensor; the physical effects of individual values
remain unverified. No threshold is classified as always-on.
Temperature and level conversions represent the emitted command, not the
actual state or capabilities of any assigned lamp. The examined firmware executes modes 0 (white) and 1 (RGB), and other
mode codes return without executing a scene in that path. The white level
is twice the regular stored brightness code; the RGB level is approximately
2.54 times its regular code. The RGB output uses the packed hue (scaled
by 254/360) and a constant native saturation of 254, not the stored
seven-bit saturation field. For a newly built full-saturation RGB scene
the regular stored saturation code is 100, not 254. Preserve an existing
unchanged saturation field, unknown modes and other raw bytes. These are
static command-output findings, not a guarantee of effective lamp color.
The generic APK codec remains unchanged.

The exact ZCL illuminance table in the firmware is:

| Raw luminosity | ZCL MeasuredValue |
| ---: | ---: |
| 1 | 3011 |
| 2 | 10001 |
| 3 | 13980 |
| 4 | 16022 |
| 5 | 18752 |
| 6 | 30001 |
| 0, 7–255 | 65535 (invalid) |

The original `read_pir_luminosity_raw()` reads the last stored sensor
level (firmware RAM `0x843B19`); it is not known to trigger a new physical
measurement. The read still preserves every raw value 0..255. The lookup
returns 0xFFFF outside the six known levels. The ZCL logarithmic inverse
`10 ** ((MeasuredValue - 1) / 10000)` is valid for the six table entries only
and gives nominal representatives of approximately 2, 10, 25, 40, 75 and
1000 lux, not calibrated values or physical class boundaries. Do not treat
0xFFFF as lux or interpolate between the levels.

The APK's display logic for thresholds 0..5 compares a known measurement
level 1..6 with `threshold + 1` (condition indicated as met for `raw <= threshold + 1`).
This is display behavior, not a verified physical triggering rule. The
meaning of thresholds 6 and 7 and invalid measurement codes cannot be
inferred from that comparison or the three-bit width. In particular there
is no established always-on threshold. There is no threshold-to-lux table,
threshold evaluator, polling interval, availability policy or sensor
entity in the library. The APK's two-second UI polling delay is not a
firmware response timeout or a measurement interval.

Static wire evidence: 0x7914–7948 copies C0–C8; 0x6FA0/0x7102–711C
passes sensor parameters; 0x6D50–6D60 handles the local duration scale;
0x7442–74EC emits RGB and temperature values; 0x4884–489C indexes the
illumination table at 0x2BDEC in the examined image.

## Single target group (firmware-derived commands)

The single target group field in `ProvisioningSettings` is unchanged.
The sensor's destination and lamp membership are distinct protocol objects:

| Operation | Opcode | What it accesses |
| --- | --- | --- |
| Provisioning | 0x03 | Network settings including the initial single target group |
| Read lamp membership | 0x08 | Addressed membership list (not the PIR destination) |
| Write lamp membership | 0x0C | Addressed membership list (not the PIR destination) |
| Read PIR target group (experimental) | 0x10 | Local single destination |
| Write PIR target group (experimental) | 0x0F | Local single destination LE16 |

The two independent target-group commands are retained because the firmware
has a dedicated read/write path for the sensor's stored destination itself.
They could allow inspecting or changing the destination of an already
provisioned sensor without changing its network credentials, reprovisioning
it or altering the members of any lamp group. They are unnecessary if the
destination remains fixed and only lamp memberships change.

The independent 0x10 and 0x0F command builders are candidates derived
from static firmware analysis, not APK property encoders or captured
radio exchanges. The exact accepted query length and actual response
behavior still need a physical sensor.

- In the examined firmware the dispatch table at file offset 0x2C434 has
  entries 0x10 → 0x8958 and 0x0F → 0x8964 (runtime addresses minus
  0x6A000); the separate 0x08/0x0C entries are not these functions.
- Firmware 0x8958–895C calls the group read function; 0x533C–5366 builds
  a 0x10 notification followed by the group LE16.
- Firmware 0x8964–897A reads the little-endian group field and invokes the
  store path. It also calls a generic ACK encoder; the extra fields are
  not classified as a correlated device ACK here.
- The stored halfword is also used by the provisioning and native
  light-destination paths. The local read path (0x8378, 0x533C) and storage
  path (0x8384, 0x8310) do not use the lamp membership forwarding/late
  fallback response mechanism.

`read_pir_target_group(timeout=...)` issues one local query and returns
`Result[int]`; `set_pir_target_group(group_address)` performs one local
write without tracking an ACK. A raw uint16 is encoded, without assigning
meaning to unusual addresses. The reply parser preserves any raw uint16.
Neither request carries a separate device destination. The caller chooses
the directly connected sensor, whether to use these unvalidated commands,
valid allocated group addresses, lamp memberships and any subsequent
queries. No group allocation, validation against an integration inventory,
preflight, verification, provisioning change or automatic follow-up occurs.
An application may use 0x10 when inspecting an already provisioned sensor,
or explicitly issue 0x0F followed by 0x10 on the same connection. It must
validate the returned address against its own group inventory and distinguish
a matching readback, a different actual address, and an absent or invalid
response. No assumed previous target or implied device ACK is returned.
No fixed two-second timeout, automatic retransmission, lamp-specific
validity window or reprovisioning fallback is added to the library.

## Native motion and illumination state

The EPIR-Zm firmware registers endpoint 4 with Occupancy Sensing (0x0406),
Illuminance Measurement (0x0400) and Poll Control (0x0020), in addition to
Basic and Identify. Its Occupancy attribute 0x0000 (Bitmap8) is updated by
accepted motion events and cleared by the local configured motion timeout;
repeated accepted motion updates the timer. The occupancy state is not
based on a lamp acknowledgement or detected lamp on/off state. Nightlight
alone does not imply occupancy. Changing the motion configuration can clear
the runtime flag without an immediate observed occupancy update; the actual
behavior in this case remains a hardware question.

The examined firmware contains ZCL Read Attributes and reporting paths for
this native state, including Configure Reporting and Report Attributes.
Actual endpoint accessibility, binding, reporting delivery, timing and
persistence are not established by static analysis. These Zigbee commands
are not AwoX BLE opcodes. No dedicated BLE occupancy query or notification,
or a verified gateway path, has been found in the examined APK and firmware.
The generic frame encoder is not evidence of arbitrary Zigbee forwarding.
No motion stream can be inferred from lamp state, the configuration bits,
or the battery-related advertisement field. Native Zigbee access would
require a separately verified appropriate transport and network membership.

## Experimental advertisement field

`AdvertisementRecord.epir_zm_battery_candidate_raw` exposes the unsigned raw
manufacturer byte at offset 16 only for the examined 29-byte layout and
matching advertised EPIR-Zm model, firmware 3.0.2 and hardware 4.64 bytes.
See [Advertisement API](ADVERTISEMENT_API.md#experimental-epir-zm-advertisement-field).
It is a firmware-derived battery-related candidate, not a validated battery
percentage, a battery entity or a guarantee of matching firmware build.
No motion status is inferred from this or any other advertisement field.
The existence of a passive raw byte is not evidence of a stable battery
entity, and matching firmware metadata alone is not proof of the firmware
build. The native Zigbee cluster list examined does not establish a Power
Configuration (0x0001) battery attribute. Poll Control is not such an
attribute. See [Advertisement API](ADVERTISEMENT_API.md#experimental-epir-zm-advertisement-field)
for the static candidate evidence and limitations.

## Static evidence and outstanding hardware checks

Source identification (no firmware images or private captures are distributed):

| Source | SHA-256 |
| --- | --- |
| AwoX Home Control APK 1.14.12 | `5dd44d49ba5ad10baddd236879d2110a39845c1a5fc0992a2c2740ef85bdb3ad` |
| `EPIR_Zm_jing_xun_4.64_SMLZigbeeBle_master_3.0.2_1610_c8b45a04.bin` (202852 bytes) | `dcaf64b67672777377ce6c4011ba1130565eab61219e6a46505a62e6385d8a3d` |
| RGB+TW HW 4.62 reference lamp firmware | `c221034296c8f7779abec8db2a275cf1c963c8e4b78ffc635f46e47617965ccb` |

Useful trace points (firmware file offsets unless identified otherwise):

- EPIR-Zm dispatcher table 0x2C434; 0x10/0x0F entries at opcodes 16/15;
  0x536C–539E encodes the nine-byte readback, 0x7914–7948 copies the write.
- 0x6DE8–6E56 initializes settings; 0x6E60 loads stored values. APK
  `i9/m.c` allocates a zeroed nine-byte buffer and writes known C8 fields.
- 0x76A8/0x76FE and 0x7734–777E are the motion/nightlight/expiry paths;
  0x62E4–62F2 updates occupancy. The endpoint-4 cluster table is at 0x2BF54,
  occupancy attribute table at 0x2BFC4, foundation dispatcher at 0x1F064.
- 0x7082–709C stores the illumination level; 0x8936–893A reads it;
  the ZCL lookup table is at 0x2BDEC. APK `sd/m.d` has the display comparison
  (DEX code-unit offsets 0x01E9–0x0234), `sd/i0.invokeSuspend` the UI delay.
- Across the 21 Modern Mesh lamp images the Format-2 slot 0x13 is the
  default handler, as checked against surrounding dispatcher entries. In
  RGB+TW HW 4.62, the table is at 0x48348, entry 0x13 points to file offset
  0x10662 (runtime 0x7A662), which uses status 0x82.

Still to verify with physical PIR hardware: accepted exact frame lengths for
0x0F/0x10 and replies, read/write timing and correlation, smartphone-mode
lifetime, persistence of configuration and target address across power loss,
actual motion/nightlight behavior, physical duration (including raw 0),
sensitivity and threshold effects (including threshold codes 6 and 7), emitted light values,
Zigbee reporting, and battery candidate interpretation. Offline tests verify
codecs, frame layout, and fake-transport behavior only.

## Scope

The library exposes only the protocol values, decoders, and explicit
individual operations described above. No automatic PIR polling, native
BLE motion status, battery percentage decoder, device-specific session mode,
configuration workflow or simulation of sensor actions is introduced.
See [Example 19](../examples/app_19_pir_sensor.py) and the
[Command reference](COMMAND_REFERENCE.md).
