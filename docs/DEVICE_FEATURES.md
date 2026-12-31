# Model-specific protocol features

Model descriptors describe the functions associated with registered
device models. They are not a negotiated hardware capability list.
Use the [model metadata](#model-metadata) below to look up registered
names, descriptor codes, light controls, zone properties and temperature
ranges. A descriptor can name a function that is not implemented by the
library; the [Command reference](COMMAND_REFERENCE.md) lists the available
operations.

## Model metadata

`lookup_model(name)` returns an `AwoXModel` for a registered name, or `None`.
`model.friendly_name` returns the registered model
`friendlyName`, for example `EGLO Zigbee RGB+TW` for `EGLO-ZM-RGB-TW`.
A directly constructed `AwoXModel` with an unregistered name returns `None`.
Use the model object to read its metadata together:

- `properties` returns the app descriptor tuple, preserving order and duplicates.
- `is_dual_zone` indicates that the descriptor defines Dual Zone controls.
- `zone_properties(zone)` returns the app controls for zone 0 or 1, or `None`.
- `fixed_white_picker_percent` returns the app picker coordinate when defined, or `None`.

These attributes describe the app descriptor. Device support and library
implementation depend on the specific function. `lookup_model_properties(name)`
returns the same descriptor tuple as `model.properties` for a registered model,
or `None` if the name is unknown. Use
`lookup_models_by_code(record.model_lookup_code)` to get all matching
`AwoXModel` entries from an advertisement, including aliases. It returns an
empty tuple for an unknown or invalid code. `registered_model_code(name)`
returns the raw two-byte descriptor code for a registered name, or `None`.

`AwoXModel.color_temperature_range_kelvin` returns `(min_kelvin, max_kelvin)`
for adjustable white. Models with a documented range specific to their model
name use that range. Other models with adjustable white, including Dual Zone
models with no documented zone-specific limits, use the 2200–6500 K control
range. Actual limits can vary by device. Fixed-white and RGBW models, and
other devices without adjustable white, return `None`. Kelvin setters use
protocol limits independently of this property.

`lookup_dual_zone_properties(model_name, zone)` exposes the APK's controls
for the two zones of known Dual Zone models. Zone 0 includes RGB, while both
zones expose power, brightness and white temperature. An unsupported model
or zone returns `None`.

`lookup_fixed_white_picker_percent(model_name)` returns the APK's fixed
white-picker setting for a known model (`80` for `EGLO-ZMB-RGB-W`) or
`None`. The value describes the app's picker coordinate. Actual LED color
temperature depends on the device.

## PIR model descriptor

The registered `EPIR-Zm` model has friendly name `EGLO Zigbee PIR Sensor`
and descriptor code `20 58` (descriptor byte order). Its configuration
operations are described in [PIR configuration and luminosity](PIR_BEHAVIOR.md). The
firmware-derived single-target-group operations and raw advertisement byte
are experimental; no native BLE motion status or battery percentage is
exposed.
The byte-exact write container and static firmware unit conversions are
separate from the original APK codec. Only white and RGB scene execution
is established by the examined firmware, with constant full RGB saturation.
This does not change the generic APK codec or impose an automatic model gate.
The legacy `EPIRm` is not this profile. Native Zigbee occupancy/illuminance
paths are not evidence of a BLE event stream or general lamp gateway.
See [model scope and firmware findings](PIR_BEHAVIOR.md#model-and-evidence-scope).

## Feature documentation

| Device or feature | Protocol documentation |
| --- | --- |
| Lamp power, brightness, color, effects | [Immediate lighting](LIGHTING_BEHAVIOR.md#immediate-lighting) |
| Dual-Zone | [Dual-Zone lighting](LIGHTING_BEHAVIOR.md#dual-zone-lighting) |
| Group and home control | [Quiet Mode](LIGHTING_BEHAVIOR.md#quiet-mode) |
| Native scene slots | [Native scenes](LIGHTING_BEHAVIOR.md#native-scenes) |
| Power return | [Power-cut configuration](LIGHTING_BEHAVIOR.md#power-cut-configuration) |
| Timer, programs, dawn, nightlight, presence and device clock | [Scheduled routines](ROUTINE_BEHAVIOR.md) |
| EPIR motion and nightlight settings, raw luminosity | [PIR configuration and luminosity](PIR_BEHAVIOR.md) |
| Lamps and ERCU/PIR network membership | [Mesh groups](MESH_GROUP_BEHAVIOR.md) and [Provisioning](PROVISIONING.md) |
| Advertisement and notification layouts | [Advertisement and status decoding](ADVERTISEMENT_API.md) |

Use the registered model metadata to choose supported operations.
For controller provisioning, use the device-specific network/group
operations rather than treating a remote control or PIR as a lamp.
The library does not implement a general controller button-event stream,
motion-event stream or device capability negotiation.
