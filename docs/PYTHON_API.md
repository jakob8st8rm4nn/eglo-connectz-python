# Python API and response windows

## Contents

- [Session and targets](#session-and-targets)
- [Bluetooth transports](#bluetooth-transports)
- [Command naming](#command-naming)
- [Lighting values](#lighting-values)
- [Model metadata](#model-metadata)
- [Status queries](#status-queries)
- [Device request results](#uniform-results-for-device-requests)
- [Response tracking](#explicit-response-tracking)
- [Configuration editing](#immutable-configuration-editing)

## Session and targets

`AwoXMeshSession(transport_factory, credentials, devices=None, ...)` performs no
I/O until `connect()` or async-context entry. The callbacks `on_notification`,
`on_status`, `on_mesh_status`, `on_disconnect` are synchronous. Callback
exceptions are logged and isolated from session processing. `lamp(id)` returns a typed `Lamp`; `group(address)` and
`broadcast()` return typed `MeshTarget`. This enables method suggestions in
editors such as Pylance.

Use `await session.disconnect(wait_for_cleanup=True)` when the caller needs
to wait for any pending cleanup, including after interrupted setup. Cleanup
errors propagate to the caller. Use a caller-side timeout to limit the wait.
Cancellation leaves the cleanup running and reconnection stays blocked until
cleanup succeeds. The default `await session.disconnect()` can return while
cleanup of an interrupted connection attempt is still pending.

## Bluetooth transports

For ESPHome, use `ESPHomeProxy.create_transport(mac)`. For local Linux Bluetooth,
install the `bluez` extra and supply `BleakGattTransport(device)` to the session
transport factory, where `device` is a Bleak-discovered BLEDevice. A caller that
supplies a route-aware `client_factory` can also pass `esphome_backend_type`.
The supplied factory follows the same calling convention as the ESPHome factory.
It must create a new, unconnected client with the supplied disconnect callback
on each attempt. A transport returned by `ESPHomeProxy.create_transport()`
belongs to the proxy context that created it.

`BleakGattTransport` can use local BlueZ and, with the corresponding backend
type supplied, ESPHome routes. `ESPHomeNoCCCDTransport` only accepts ESPHome
routes. During deferred Home Assistant selection it skips local candidates
before a connection slot is reserved. It rejects an incompatible selected
backend before native Connect without disconnecting that backend.

The local adapter normally uses BlueZ notifications. The workaround for the known
mislabeled 1911 descriptor requires permission to open a passive Linux Bluetooth
monitor socket. Standard notifications can work without that permission.

If the lamp already has a local BlueZ BLE connection, the transport raises
`CommunicationError` before the mesh login and leaves the existing link open.
Reuse the existing `AwoXMeshSession` when you own it. For a route-aware factory,
local BlueZ candidates are checked before Home Assistant reserves a connection
slot. Its route selection can continue with an eligible ESPHome candidate. The transport
requires either a client with a selected backend or a Home Assistant wrapper
that exposes its route selection. If the state of the selected BlueZ link
cannot be verified, connection setup fails. This check does not reserve the
link against other applications.

If a direct Bluetooth transport is disconnected while its native connect is
still running, `transport.disconnect()` may return before that attempt settles.
The transport retains the old attempt and refuses a new connect until cleanup
succeeds. Use the session's `disconnect(wait_for_cleanup=True)` to wait for
complete cleanup.

Each built-in BLE transport retains one physical connection owner until its
cleanup is complete. A failed disconnect or logical connection loss immediately
invalidates that owner for new GATT operations, even if the BLE backend still
reports a connected link. Retry cleanup with `disconnect()`; a replacement
client is not created until that cleanup succeeds. Loss is reported once per
attempt. Late read and write completions from a superseded owner raise
`ConnectionLost`; this cannot retract a write that was already sent.
Direct transport callers must serialize their own outstanding GATT operations
with teardown. Use `GattChannel` or the session for tracked GATT-worker cleanup.
The ownership guarantee is per transport, not a reservation across independent
sessions or applications accessing the same physical device.

An interrupted ESPHome notification registration may still be running on the
proxy. Close the transport before subscribing again. When using a mesh session,
`await session.disconnect(wait_for_cleanup=True)` waits for the old link and
notification callback to be cleaned up before a new connection can reuse them.
A cleanup timeout leaves the old attempt owned by the transport so cleanup can
be retried explicitly.

After connecting, `await transport.get_mtu_size()` returns the reported ATT MTU
or `None` if unavailable. ESPHome uses the value already reported by its client.
The Linux transport reads the existing value over D-Bus without renegotiating it.
A direct transport caller must run `discover_services()` before reading the
BlueZ MTU. Session setup already performs service discovery.
The application decides which clock commands to send.

## Individual device addresses

`awox.is_valid_unicast_mesh_id(value)` checks whether a value can identify an
individual device. It accepts integers from `0x0001` to `0xFFFE`, excluding
group addresses `0x8000`–`0x80FF`. Booleans, strings, and `None` return `False`.
Use it to filter imported or discovered IDs before creating a session.
It checks the address only and performs no Bluetooth I/O.

## Command naming

| Prefix | Meaning |
| --- | --- |
| `set_...` | Change a device setting. Whether it waits for a device reply depends on the method. |
| `write_...` | Send a setting change and return after the GATT write. Available for groups, power-cut mode, timer, program, presence and time with timezone. |
| `read_...` | Request a device value. The return contract describes how a missing or invalid reply is represented. |
| `get_...` | Return an available cached value without a Bluetooth request. |

See the [command reference](COMMAND_REFERENCE.md) for arguments and the
[operation table](#observable-contracts-for-public-convenience-operations) for
the reply a method tracks.

## Lighting values

Brightness percentages map 0–100% to protocol values 2–254. Raw brightness
accepts 1–255 for regular and Dual-Zone commands. `set_hs()` and
`set_dual_zone_hs()` take hue in degrees from 0 through 360 inclusive and
saturation in percent from 0 to 100. A 360° input encodes as raw hue 254.
Use `awox.hs_to_native(hue_degrees, saturation_percent)` to compute the
same raw pair as the immediate `set_hs()` and `set_dual_zone_hs()` commands.

The `*_hs_raw()` methods take raw hue 0–254 and saturation 0–255. White temperature accepts 153–454 mired. The Kelvin setters encode 2200 K as 454 mired.
The `*_color_temperature_kelvin()` methods convert Kelvin to mired.
The `*_color_temperature_percent()` methods take an integer warmth percentage
from 0 (cold) to 100 (warm), using 153–454 mired by default. Optionally pass
`temperature_range_kelvin=(warmest_kelvin, coldest_kelvin)` to use a different
range within the protocol limits, for example `(2700, 6500)`. No model lookup
or automatic device-specific clamping occurs. See [Temperature and color
conversion](#temperature-and-color-conversion) for the corresponding stored
configuration inputs and inverse conversion.

The typed percentage setters reject out-of-range values. The legacy low-level
`awox.lighting.set(destination, "white_temperature", value)` and brightness
property encoders retain their original APK clamping behavior for integer
inputs outside 0–100; use the typed methods for strict validation.

For ordinary lighting methods with a `transition_ms` parameter, use an integer
multiple of 100 ms from 0 to 6,553,500 ms. The default is 200 ms. Zero requests
an immediate change. The upper limit is the frame field's capacity. Actual
transition timing depends on the device. `set_power()` has no transition parameter.

Each ordinary lighting setter sends its own command. An application that
requires a separate power command or spacing between writes supplies those
steps explicitly.

## Model metadata

`lookup_model(name)` returns an `AwoXModel` for a registered name, or `None`.
`model.friendly_name` returns the original HomeControl 1.14.11 model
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

## Status queries

Use `await lamp.read_status()` to wait for a status result or
`await lamp.request_status()` to send once and observe any later reply through
the cache or callbacks. `await mesh.request_status(destination)` also accepts
group and broadcast addresses. Use `awox.status.status_query(destination)`
to build the same 0x0A frame without sending it.

`read_status()` waits for the main lamp state (zone 0 on a Dual Zone lamp).
It accepts `da.b`, `da.c` or the
previously supported `da.d` layout. For `da.b`, supply the known APK model
name when creating the session, for example
`AwoXMeshSession(factory, credentials, {mesh_id: mac}, device_models={mesh_id: "EGLO-ZM-RGB-TW"})`.
This layout carries the full MAC and leaves `LampStatus.product_code` as
`None`. For compact `da.c` white status, `temperature_percent_raw` retains
the received value. Values from 0 to 100 also yield an approximate Mired
value through the APK's percentage conversion. For `da.c` and `da.d`, an
unknown configured model name can fall back to an unambiguous lamp code in
the packet. `da.d` always requires a recognized lamp
code. A matching read and the cache use the same observation and receive
timestamp. The result remains tied to that reply if the cache receives a newer
observation before the waiting caller resumes. The raw status remains available through `mesh.mesh_states` and
`on_mesh_status`.

Dual-Zone setters accept integer zone numbers 0 and 1.

For a known Dual Zone model registered with `device_models`,
`lamp.get_status(zone=0)` and `lamp.get_status(zone=1)` read the two cached
zone states. `mesh.get_status(mesh_id, zone=...)` provides the same access.
Omit `zone` or use `lamp.status` to read the main state. Both valid zone
reports can invoke `on_status`, including repeated observations, with
`LampStatus.zone` set to 0 or 1. The raw and typed caches are updated before
`on_mesh_status` runs. A newer observation for the same lamp and zone can
supersede a pending `on_status` callback. The raw `on_notification` callback
still receives both notifications once while the original connection stays
valid, even if a nested callback delivers the newer one first. If a callback
closes or replaces that connection, remaining callbacks for its old
notification are skipped. `StatusStore.on_change` only fires when
its stored lamp state changes. For normal lamps `zone` is `None`. The raw frame preserves the received byte as `zone_raw`.
For valid reports from known Dual Zone models, raw value 1 maps to zone 0
and all other values map to zone 1, following the APK's state handling.
Zone 1 exposes power, brightness and white temperature. Its
color mode, color values and effect flags are unavailable (`None`).
The typed cache keeps the last valid observation for each zone until it
expires or the session closes. The raw cache may include newer frames that
were rejected by the lamp model check.
Use `mesh.mesh_states` to inspect the original `MeshStatusFrame`.
Use `await lamp.request_status()` to send a fresh query separately.

`LampStatus` keeps `brightness_raw`, `hs_raw` and
`white_temperature_mired`. The `hs_raw` tuple contains the reported hue and saturation bytes. When
both bytes are in the setter's range, use `set_hs_raw(*status.hs_raw)`.
The computed `hs` tuple uses the units accepted by `set_hs(*status.hs)`.

The status provides these computed properties:

| Property | Value |
| --- | --- |
| `brightness_percent` | Integer 0–100 using the APK's clamped 2–254 conversion. |
| `color_temperature_mired` | The same reported or derived value as `white_temperature_mired`. |
| `color_temperature_kelvin` | The available white temperature, rounded to integer Kelvin. |
| `color_temperature_percent` | Derived integer warmth on the original 153–454 mired scale, or `None` if unavailable or outside that range. |
| `get_color_temperature_percent(temperature_range_kelvin=…)` | Same interpretation on an optional custom Kelvin scale. |
| `hs` | Hue in degrees (0 up to 360) and saturation in percent (0–100). |
| `rgb` | Three RGB values (0–255), calculated at full HSV value. Use the separate brightness field for dimming. |

Unavailable color or white-temperature values return `None`. These properties
are computed from the status already received.

## Uniform results for device requests

All ordinary response-waiting `read_...` and confirmed `set_...` methods
on `AwoXMeshSession` and `Lamp` return `awox.Result[T]`. Check the operation
with `result.success`, then use `result.response` for the original typed
payload and diagnostics:

```python
result = await lamp.read_power_cut_mode()
if result.success:
    assert result.response is not None
    print(result.response.mode)

result = await lamp.set_power_cut_mode("previous")
if not result.success:
    print("Not positively acknowledged:", result.response)
```

A negative or unknown ACK, an explicit read error, a missing reply or an
incomplete multi-part response has `success=False`. A successful read may
contain zero, an empty group list, disabled settings, or an unknown but
validly decoded mode. When no reply arrives, `response` is usually `None`.
Confirmed schedule writes still return a `ScheduleWriteResult` in
`response` even if no ACK arrives. Its ACK fields can be `None`, and
`end_sent` records whether the second write was sent. A partial read or write
preserves any decoded parts. Domain properties such as `valid`, `complete`
and `status_code` retain their meaning on the payload.

Use `result.success` to check the outcome and `result.response is not None`
to check for a decoded payload or schedule write details.
`bool(result)` reflects `success`. When using a static type checker, narrow
`response` before accessing it, and narrow the optional `end` for paired
schedules. Validation errors, transport failures and cancellation propagate.

An ACK without a transaction ID can match a later request with the same
opcode, address and routine if the earlier ACK arrives in the later request's
reply window. After a timeout, use readback to check the stored setting where
a read operation is available.

## ACK-waiting convenience methods

`set_mesh_groups(..., timeout=15)` returns `Result[MeshGroupSetResponse]`.
For the explicit factory ID 0 / FFFF ACK exception, see [Provisioning](PROVISIONING.md#explicit-single-steps).
`set_power_cut_mode(..., timeout=15)` returns `Result[PowerCutSetResponse]`.
`set_presence_simulator(..., timeout=15)` returns `Result[PresenceSetResponse]`.
A positive ACK is not proof of persistence. No implicit readback, retry,
rollback or acknowledgement for other group members occurs.

`write_timer()` and `write_program()` each send one 0x33 record and return
after the GATT write. A timer uses routine 2. `read_program()`,
`set_program()` and `write_program()` accept `slot=1` (routine 3, the default)
or `slot=2` (routine 4). When writing, the settings must match the selected
slot. Use `ScheduleWritePart.clock(4, ...)` to build new settings for slot 2,
or `ScheduleWritePart.from_read(result.response.start)` after a successful
read of that slot. Program results expose the requested `slot`.

`set_timer()` and `set_program()` each send one 0x33 record and return
`Result[ScheduleWriteResult]`. `set_nightlight()` and `set_dawn_simulator()` handle the
APK's two-part sequence and normalize the outgoing part markers (0x10, 0x11).
**The second part is transmitted only after a 0x99 response to the first**.
`read_nightlight()` and `read_dawn_simulator()` read a valid first part before
asking for the second; a missing part is not interpreted as an empty setting.
All ordinary reply/ACK methods default to 15 seconds. Each schedule part has
its own reply window starting after its GATT write completes; replies received
during the write are also captured. Waiting for locks or GATT completion does
not consume that window. The per-device schedule lock still spans the full
operation. A two-part operation may therefore wait up to 30 seconds for replies
by default, in addition to queue and transport time. Transport and provisioning
timeouts are separate and unchanged.
For paired writes, `result.response.end_sent` indicates that the second GATT write completed,
even if its device reply was absent. `set_schedule_part()` exposes a single write for
callers who explicitly own their own flow.

`set_time()` performs a 0x30 write without an ACK wait.
`write_time_with_timezone()` sends 0x29 and returns after the GATT write.
`set_time_with_timezone(..., timeout=15)` waits for a 0x29 status and returns
`Result[Time29Ack]`. The reply timeout must be greater than zero and at most
60 seconds. The GATT watchdog and time spent waiting for the write lock are
separate. [Example 20](../examples/app_20_sync_time_with_timezone.py)
runs `set_time_with_timezone()` as a task and starts `set_time()` about 250 ms
later, independently of the 0x29 result. Both commands use the same timestamp.
The example requires MTU 43 or higher and has no automatic MTU fallback.
It checks the wire format before connecting and refreshes the timestamp and
UTC offset after login. Supply a valid POSIX rule for the local timezone. The
builder checks only the encoded format and length of the rule.
For caller-built frames, `send_and_track_reply()` exposes a `Receipt` directly.
Use `awox.parse_time29_ack(notification)` to decode a 0x29 notification from
a receipt or notification callback. It returns `Time29Ack` and raises
`ValueError` for another opcode or a payload shorter than three bytes.
The 0x29 reply has no transaction identifier.

## Provisioning timeout

`provision(mesh_id, settings, timeout=20.0, ...)` performs a full explicit
provisioning attempt. The `timeout` must be greater than zero and at most 60
seconds. It bounds **only the final 0x83
completion-reply window** after the key write; it does not bound the earlier
optional group write, credentials, Pair07 read, network parameters, or cleanup.
Each preceding step uses its own transport/read limits. An absent 0x83 result
is not proof that the device stayed unconfigured; avoid automatic retries.
See [Provisioning](PROVISIONING.md) for the complete sequence and 0xA0 branch.

## Explicit response tracking

`send(frame)` encrypts the frame with the session key and performs one GATT
write after mesh login. It does not wait for a device response. `send_and_track_reply(frame, opcode, target=None, routine=None,
timeout=15, factory=False)` creates a `Receipt` and writes once. It arms the
observation before the actual GATT write, so early responses are captured.
`await receipt.wait()` returns an `ExtendedNotification | None` or propagates
connection failure. `wait(timeout=...)` may **shorten** but never extend the
original answer window. Use one waiter per receipt. A timeout or cancellation
of an active wait ends response tracking for the receipt, including for any
other caller waiting on it. Calling `wait()` again cannot capture a response
that arrives after tracking ends. Deadlines begin after the completed GATT write.
Overlapping concurrent windows are rejected (wildcard selectors and 0x80/0x82
status aliases included), and a single incoming message can satisfy at most
one receipt. A receive handler running after the absolute deadline cannot
accept a late reply even if an event-loop timer callback was delayed. An
expired window also releases its selector when a new request checks for
overlap, even if the expiry callback has yet to run.
A matched response is a local observation, not a cryptographically
correlated transaction ID.

`factory=True` only permits the factory ID0/FFFF 0x0C group ACK exception.
It is not a general bypass of address filtering.

## Provisioning

`await mesh.provision(mesh_id, settings, *, groups=None, timeout=20,
provisioning_byte=None)` is a high-level, *direct-device* enrollment workflow:
optional 0x0C group-list write (no positive-ACK gate) → Pair04/05 → Pair07
check → 0x03 network fields → 0x04 key → observe 0x83. Caller-provided `provisioning_byte=0xA0`
skips normal 0x03/0x04 sends as observed in the APK. The result is
`ProvisioningResult(completed, mesh_id)`. The direct session is closed after
any attempted sequence, including an error, so the current login cannot be reused
after credentials change. The library never scans for factory metadata, chooses
models or accounts, sleeps for the wizard timer, or retries/rolls back.

Single-step `write_mesh_groups()`, `set_mesh_credentials()`,
`read_pair_response()`, `set_network_parameters()` and `set_network_key()`
remain available. Example 26 waits one second before `provision()` for all
three supported remote models. On the three-group model it first writes the
ordered list explicitly. This timing belongs to the example.

## Notification contract

`on_notification` receives the decrypted **raw** `ExtendedNotification` created
by `awox.frames.decode_notification`: use `opcode` and `payload`; `value` is
the unchanged payload bytes. `kind` is `raw` for general messages and
`mesh_status_raw` for 0x80/0x82; neither is a device-success claim. The
0x37 message is visible to raw listeners rather than silently filtered.

`read_...` and confirmation-waiting `set_...` operations use their own
validated family parsers and return `Result` wrapping the documented domain response.
The separate, explicitly named `awox.session.decode_apk_notification` exists
for inspecting APK reference response classifications; it is **not** used by
the live callback or as a second live decoder. For the raw receive envelope
use `awox.frames.decode_notification`.


## Observable contracts for public convenience operations

The table describes the implemented operations. “None” in the Tracked reply column means the operation returns after the
transport write. Ordinary reply-waiting methods always return `Result[T]`, even on timeout.
BLE errors propagate.
Methods on `lamp` use its mesh ID; Session-level methods take a destination
where shown. No command is retried automatically.

| Method | Writes / steps | Tracked reply | Return value |
| --- | --- | --- | --- |
| `set_power()` | One control power write | None | `None` after write |
| `set_brightness_percent()` | One brightness write; percent conversion | None | `None` after write |
| `set_brightness_raw()` | One native-brightness write | None | `None` after write |
| `set_rgb()` | One RGB-to-native color write | None | `None` after write |
| `set_hs()` | One color write; hue in degrees and saturation in percent | None | `None` after write |
| `set_hs_raw()` | One native color write | None | `None` after write |
| `set_color_temperature_kelvin()` | Kelvin conversion and one white write | None | `None` after write |
| `set_color_temperature_percent()` | Percent-to-mired conversion with optional Kelvin range, one white write | None | `None` after write |
| `set_color_temperature_mired()` | One native mired white write | None | `None` after write |
| `set_candle_mode()` | One effect write | None | `None` after write |
| `set_color_cycle()` | One effect write | None | `None` after write |
| `save_scene()` / `recall_scene()` | One scene write each | None | `None` after write |
| `set_dual_zone_power()` | One 0x52-based zone power write | None | `None` after write |
| `set_dual_zone_brightness_percent()` | One 0x52-based zone percent brightness write | None | `None` after write |
| `set_dual_zone_brightness_raw()` | One 0x52-based zone native brightness write | None | `None` after write |
| `set_dual_zone_rgb()` | One 0x52-based zone RGB color write | None | `None` after write |
| `set_dual_zone_hs()` | One 0x52-based zone color write; hue in degrees and saturation in percent | None | `None` after write |
| `set_dual_zone_hs_raw()` | One 0x52-based zone native color write | None | `None` after write |
| `set_dual_zone_color_temperature_kelvin()` | Kelvin converted to mired, one zone write | None | `None` after write |
| `set_dual_zone_color_temperature_percent()` | Percent-to-mired conversion, one zone write | None | `None` after write |
| `set_dual_zone_color_temperature_mired()` | One zone mired write | None | `None` after write |
| `set_mesh_groups()` | One 0x0C group write | Addressed 0x0C | `Result[MeshGroupSetResponse]` |
| `write_mesh_groups()` | One 0x0C group write | None | `None` after write |
| `set_power_cut_mode()` | One 0x42 mode write | Addressed 0x42 | `Result[PowerCutSetResponse]` |
| `write_power_cut_mode()` | One 0x42 mode write | None | `None` after write |
| `write_timer()` | One 0x33, routine 2 | None | `None` after write |
| `write_program()` | One 0x33, routine 3 or 4 | None | `None` after write |
| `set_timer()` | One 0x33, routine 2 | 0x33/routine 2 | `Result[ScheduleWriteResult]`; missing ACK in response fields |
| `set_program()` | One 0x33, routine 3 or 4 | 0x33/matching program routine | `Result[ScheduleWriteResult]`; missing ACK in response fields |
| `set_nightlight()` | 0x33 routine 5; routine 6 only after 0x99 | 0x33 per sent part | `Result[ScheduleWriteResult]`; reports unsent/unanswered part |
| `set_dawn_simulator()` | 0x33 routine 7; routine 8 only after 0x99 | 0x33 per sent part | `Result[ScheduleWriteResult]`; reports unsent/unanswered part |
| `set_schedule_part()` | One 0x33 routine write | None | `None` after write; caller decides follow-up |
| `set_presence_simulator()` | One 0x3B config write | Addressed 0x3B, routine 1 | `Result[PresenceSetResponse]` |
| `write_presence_simulator()` | One 0x3B config write | None | `None` after write |
| `set_pir_settings()` | One unaddressed 0x11 config write | None | `None` after write |
| `set_quiet_mode()` | One 0x40 write. When enabling, `parameter` is the duration in seconds. | None (0x40 notifications are not matched to individual writes) | `None` after write |
| `set_time()` | One 0x30 clock write | None | `None` after write |
| `set_time_with_timezone()` | One 0x29 time-rule write | 0x29 | `Result[Time29Ack]` |
| `write_time_with_timezone()` | One 0x29 time-rule write | None | `None` after write |
| `set_mesh_credentials()` | Pair04/05 credential writes | None. Use `read_pair_response()` to check Pair07 | `None` after writes |
| `set_network_parameters()` | One 0x03 network-parameter write | None | `None` after write |
| `set_network_key()` | One 0x04 key write | None | `None` after write |
| `provision()` | Optional 0x0C write, Pair04/05, Pair07 check, conditional 0x03/0x04, 0x83 observation | Pair07 read and 0x83; no mandatory 0x0C ACK | `ProvisioningResult(completed, mesh_id)`; missing 0x83 gives `completed=False`; invalid Pair07 raises; 0xA0 skips 0x03/0x04 |
| `remove_from_mesh()` | One removal frame | None | `None` after write; removal not independently verified |
| `request_status()` | One 0x0A query | None | `None` after write; use cache/callback for observation |
| `read_status()` | One 0x0A query | 0x80 or 0x82 matching registered identity | `Result[LampStatus]` |
| `read_mesh_groups()` | One 0x08 query | Addressed 0x08 | `Result[MeshGroupMembership]` |
| `read_power_cut_mode()` | One 0x43 query | Addressed 0x43 | `Result[PowerCutConfiguration]` |
| `read_timer()` / `read_program()` | One 0x35 request each (routine 2 / selected program routine 3 or 4) | 0x35 matching routine | `Result[ScheduleRead]` |
| `read_nightlight()` / `read_dawn_simulator()` | 0x35 start; end only when first reply valid | 0x35 matching each routine | `Result[ScheduleRead]`; partial response retained |
| `read_schedule_part()` | One 0x35 routine query | Addressed 0x35 matching routine | `Result[SchedulePart]` |
| `read_presence_simulator()` | One 0x3C routine 1 query | Addressed 0x3C matching routine | `Result[PresenceRead]` |
| `read_pir_settings()` | One 0x12 query | Unaddressed 0x12 | `Result[PirSettings]` |
| `read_pir_luminosity_raw()` | One 0x13 query | Unaddressed 0x13 | `Result[int]` (raw byte, not lux) |
| `read_pair_response()` | One Pair1914 characteristic read | GATT read, not a notification | Raw `bytes`; GATT failure propagates |

Use a direct connection to the target lamp when reading its group list for a
backup or a subsequent write. A query relayed over Mesh can return an empty
list even when the target has stored groups. Example 29 reads directly before
writing the list back.

For ordinary reply-tracking methods, `timeout` must be positive and finite;
the default is 15 seconds. The observation window starts after the GATT write
completes, with earlier replies during the write also captured. The four
confirmed schedule setters (`set_timer`, `set_program`, `set_nightlight`,
`set_dawn_simulator`) accept at most 120 seconds per part, and
`set_time_with_timezone` accepts at most 60 seconds. Other ordinary
reply-tracking methods do not impose an additional fixed upper bound.
Schedule pair methods use one full observation window per part; the per-frame
transport/GATT watchdogs are separate. The `0xA0` provisioning branch reports no conventional
`0x83` completion and closes the direct session. A missing or negative optional
0x0C reply does not gate the high-level provisioning steps. Caller-controlled
wizard timing is demonstrated in Example 26 rather than enforced by the API.

## Error and concurrency policy

Only one independent `ESPHomeProxy` context can be active per process.
Run the standalone proxy in its own process because `habluetooth` also changes process-wide Bleak references.
In Home Assistant, use its Bluetooth manager. Transport ownership does not coordinate
independent clients using the same lamp through the same proxy.
Multiple mesh sessions can use that context. Their GATT locks are separate by default.
A convenience operation waiting for a session lock raises `ConnectionLost` if
its original connection closes or is replaced before it can send. A later
time-program part also uses the original connection.

Invalid inputs are rejected before write where possible. Bluetooth/GATT errors
propagate; a missing protocol response is *not* equivalent to a failed GATT
write. Cancellation remains cancellation. One GATT link serializes its actual
writes, but replies may be addressed ambiguously. A successful write confirms
the GATT operation. To check a setting on the device, read it back when the
corresponding read operation is available.


## Immutable configuration editing

`ScheduleWritePart` and `PresenceWritePart` remain immutable byte-backed values.
The individual `with_*` methods are replaced by `with_changes`, with explicit
keyword-only parameters. Omitted fields and unrelated bits remain unchanged.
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
  one minute. Firmware may report exact multiples of 256 minutes with the
  low byte set to 1, so a submitted 256 minutes also accepts 257 for an
  enabled timer. An active readback with zero minutes does not match.
- Clock-mode programs (routine 3 or 4) may read back with clock-hour bit 6
  cleared if it was set in the submitted bytes. Unexpected setting of that
  bit and changes to other unknown bits are not accepted.

An occurrence or day rollover between writing and reading can change the
enable flag or weekdays and therefore produce a non-match. Delayed readbacks
or clock corrections may also produce a non-match. The helper does not retry,
normalize other settings, or interpret a change as successful execution.

### Temperature and color conversion

```python
await lamp.set_color_temperature_percent(50)
await lamp.set_color_temperature_percent(50, temperature_range_kelvin=(2700, 6500))
settings = settings.with_changes(temperature_percent=50,
                                 temperature_range_kelvin=(2700, 6500))
```

The default is the original AwoX 153–454 mired scale (0% cold, 100% warm).
Explicit bounds are `(warmest_kelvin, coldest_kelvin)` within protocol limits;
conversion is linear in mired using APK rounding. No automatic model discovery
or clamp is performed. This also applies to groups, broadcasts, dual-zone
commands, `routine_white_settings` and `power_cut_white_scene`.
The pure helpers `mired_from_percent` and `percent_from_mired` support both scales.
The inverse conversion clips to the chosen scale and is quantized.

`routine_hs_settings` and `power_cut_hs_scene` complement RGB builders.
Stored routines retain rounding, immediate and power-cut commands retain
truncation. Brightness is independent of RGB value. Decoded `LightSettings`
additionally exposes `temperature_kelvin`, `temperature_percent` (default scale),
`hs`, and `rgb`; `LampStatus` exposes `color_temperature_percent`.
Use `decode_light_settings(raw)` to decode exactly four unencrypted
configuration bytes into a `LightSettings` object. The decoded object
retains the original bytes.
For a model-specific display, use the matching scale in both directions:

```python
warmth = light_settings.get_temperature_percent(temperature_range_kelvin=(2700, 6500))
warmth = lamp_status.get_color_temperature_percent(temperature_range_kelvin=(2700, 6500))
```

Without a range, the methods equal the original percent properties. Missing
or invalid white values return `None`; out-of-range values on a valid custom
scale clip to 0 or 100. Percent is rounded and cannot preserve all native mired
values: keep native bytes for untouched fields and use mired for exact edits.

### Lossless power-cut scene edits

```python
from awox import power_cut_scene_with_changes

result = await lamp.read_power_cut_mode()
if result.success and result.response is not None:
    config = result.response
    if config.scene_settings is not None:
        scene = power_cut_scene_with_changes(config.scene_bytes, brightness_percent=50)
        write = await lamp.set_power_cut_mode("scene", scene)
        print(write.success)
```

The pure editor returns four bytes, not a modified observation. It supports
brightness (0–100), one temperature format (Kelvin, mired, percent with optional
Kelvin bounds), or one color format (RGB or HS), and preserves omitted bytes.
Explicit temperature/color selects white/color mode. Known 01/03 flags only;
unknown scene layouts are rejected, and an inactive scene must not be inferred
from unrelated bytes. Power/candle flags and the routine FF brightness sentinel
are not accepted as editable power-cut parameters. Power-cut color truncation
is retained. For new scenes use the existing builders.

### Power-cut and PIR configuration comparisons

After a power-cut write, read the configuration explicitly and compare the
requested mode and, for scene mode, the same four encoded scene bytes:

```python
result = await lamp.read_power_cut_mode()
if result.success and result.response is not None:
    print(result.response.matches("previous"))
    # For a scene write: result.response.matches("scene", scene)
```

`PowerCutConfiguration.matches(mode, scene=None)` compares the mode alone for
`on` and `previous`, and additionally all four native scene bytes for `scene`.
A scene argument is only valid for scene mode. Unknown modes do not match.

```python
await lamp.set_pir_settings(settings)  # PirSettings
result = await lamp.read_pir_settings()
print(result.success and settings.matches(result.response))
```

`PirSettings.matches(readback)` compares the nine bytes produced by the
existing encoder with the original nine bytes in `readback.raw_settings`.
Decoded PIR fields can lose information (rounding, unknown bits and sequence
values), so the readback is not re-encoded. `raw_settings` is `None` for a
newly constructed instance or one edited with `dataclasses.replace()`;
those instances cannot serve as readbacks. The field is read-only and does
not affect dataclass equality. Encoding continues to use the existing field
values, not `raw_settings`.

Both comparisons are pure, return a boolean and do not send commands, wait
for ACKs, retry or change the configuration. Check read success separately
and ensure the readback belongs to the intended device. The unaddressed PIR
write and reply do not establish device identity. A match confirms only the
compared configuration, not that a particular write caused it or that a
future light action will occur.

### Schedule read and edit semantics

See [Scheduled routines](ROUTINE_BEHAVIOR.md) for execution and readback behavior.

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

See [stored routine behavior](DEVICE_FEATURES.md#stored-light-settings-and-routines) for transition ranges, power actions and special values.

### Weekday masks for paired clock schedules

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

Both repeating and nonrepeating clock routine pairs use this mask calculation. Each routine executes independently. With `repeat=False`, each execution clears the corresponding weekday bit and disables the routine once the mask is empty. Enabling a window after its intended start can cause the end action to execute before the next start. The helper does not perform calendar-aware first-run handling.
