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
`on_status`, `on_mesh_status`, `on_device_identity`, `on_disconnect` are synchronous. Callback
exceptions are logged and isolated from session processing. `lamp(id)` returns a typed `Lamp`; `group(address)` and
`broadcast()` return typed `MeshTarget`. This enables method suggestions in
editors such as Pylance.

Use `await session.disconnect(wait_for_cleanup=True)` when the caller needs
to wait for any pending cleanup, including after interrupted setup. Cleanup
errors propagate to the caller. Use a caller-side timeout to limit the wait.
Cancellation leaves the cleanup running and reconnection stays blocked until
cleanup succeeds. The default `await session.disconnect()` can return while
cleanup of an interrupted connection attempt is still pending.

### Device identities and mapping updates

The optional `on_device_identity(frame: MeshStatusFrame)` callback receives
each structurally decoded `0x80`/`0x82` status before registered-device
identity matching. It is an observation stream, not a discovery guarantee:
it includes unknown or conflicting addresses, repeated status reports and
all raw zones. A compact status contains only four transmitted MAC bytes
(`mac_embedded_full=False`); the displayed prefix is reconstructed. The
callback does not establish a full MAC identity, reachability of unobserved
devices, or uniqueness of an address across the mesh. The ordinary typed and
raw status caches and callbacks still require a matching registered identity.

For comparisons against known devices, use the same pure protocol helpers as
the internal status store:

```python
from awox import matches_device_mac, status_mac_tail

matches = matches_device_mac(
    frame.mac_address, known_mac, full=frame.mac_embedded_full,
)
# Hashable four-byte suffix in compact status wire order.
tail = status_mac_tail(known_mac)
```

Both helpers expect colon-separated six-octet Bluetooth addresses (case
insensitive). A malformed or absent address never matches;
`status_mac_tail()` raises ValueError on an invalid address. Full matching is
the default; opt into suffix matching only for a decoded compact observation
with a reconstructed prefix. A suffix match is not authentication or proof
of a unique physical identity. The caller must handle ambiguous suffixes,
mesh-ID conflicts and observation freshness.

The caller owns identity and conflict decisions and may replace the mapping
on the owning event loop without reconnecting:

```python
# Full replacement, including unchanged devices and their known model names.
mesh.update_device_mapping(devices, device_models=device_models)
lamp = mesh.lamp(mesh_id)
```

Both mappings are validated before publication. Omit `device_models` (or
pass `None`) to clear previously supplied model metadata. Unchanged
address/MAC/model entries retain their observations and target handles;
changed or removed entries lose their cached status, and old `Lamp`
handles cannot be reused even if the same address is later registered again.

Mapping replacement is synchronous and may run during active commands,
including inside `on_device_identity`. It performs no Bluetooth I/O,
wait, reconnect or retry. Commands for unchanged addresses are unaffected.
A pending command for a changed address checks its original generation at
existing operation locks and immediately before the GATT write. An obsolete
`Lamp` handle or pending operation raises `DeviceMappingChanged` (a
`ValueError` subclass importable from `awox`), not `ConnectionLost`. A
multipart operation does not continue with a different identity. A write
already submitted to the backend cannot be retracted; a send-only result
reports the GATT write, not delivery to a particular device.

An affected receipt (command destination or explicit response target)
is invalidated even if it already captured a reply. Waiting on it raises
`DeviceMappingChanged`. Its selector remains reserved until the original
reply deadline or connection loss, so a new overlapping tracker is rejected
rather than immediately accepting a delayed old reply. For example, an
addressed PIR request has a destination even though its reply has no source
address. Its old wildcard selector must remain reserved for that response
opcode. Ordinary time and provisioning commands with no device address are
not invalidated by an unrelated mapping change. Other selectors can continue.

Address checks cover the known addressed command layouts (including raw
frames in those layouts). The library does not guess the destination of an
unknown/opaque query. An explicit `target` on `send_and_track_reply()` is
also checked. A caller holding numeric destinations, prepared frames or
work not yet submitted to the session must update those separately; the
session cannot infer their earlier intended identity. The wire protocol has
no transaction ID, so delayed replies beyond the reserved window, across
independent sessions or after an earlier timeout/cancellation remain
ambiguous. There is no automatic command replay or application-level
mesh-ID management.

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

## Individual device addresses

`awox.is_valid_unicast_mesh_id(value)` checks whether a value can identify an
individual device. It accepts integers from `0x0001` to `0xFFFE`, excluding
group addresses `0x8000`–`0x80FF`. Booleans, strings, and `None` return `False`.
Use it to filter imported or discovered IDs before creating a session.
It checks the address only and performs no Bluetooth I/O.

For native group addresses use `awox.is_valid_group_address(value)`.
`awox.validate_lamp_groups(addresses)` validates and returns a tuple of at most
`awox.MAX_LAMP_GROUPS` (7) distinct ordinary group addresses. Both lamp
membership setters call this validator before sending the frame. The generic
session methods and raw group encoder keep their wire-level input contract.
See [Mesh groups](MESH_GROUP_BEHAVIOR.md#writing-memberships).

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

See [Lighting behavior](LIGHTING_BEHAVIOR.md) for native ranges, conversion,
transitions, effects, Dual-Zone commands and stored light states. The typed
setters expose explicit values and perform one write per call.

## Model metadata

See [Model metadata](DEVICE_FEATURES.md#model-metadata) for the registered models, descriptor fields and lookup helpers.

## Status queries

Use `await lamp.read_status()` to wait for a status result or
`await lamp.request_status()` to send once and observe any later reply through
the cache or callbacks. `await mesh.request_status(destination)` also accepts
group and broadcast addresses. Use `awox.status.status_query(destination)`
to build the same 0x0A frame without sending it. Address zero is supported by
both session status methods only in an explicit direct factory session. See
[Provisioning](PROVISIONING.md#direct-address-zero-sessions).

`read_status()` waits for the main lamp state (zone 0 on a Dual Zone lamp).
It accepts `da.b`, `da.c` or `da.d`. See
[Connected mesh status](ADVERTISEMENT_API.md#connected-mesh-status) for
the three wire layouts. For `da.b`, supply the known APK model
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
See [zone decoding](ADVERTISEMENT_API.md#connected-mesh-status) for the raw-to-logical mapping.
Zone 1 exposes power, brightness and white temperature. Its
color mode, color values and effect flags are unavailable (`None`).
The typed cache keeps the last valid observation for each zone while the
session is connected and that identity remains registered. The optional
`status_max_age` constructor argument is a positive, finite number of seconds;
it filters both typed and raw cached access by receive timestamp. The default
`None` applies no age filter; this is not a background expiration timer.
The raw cache may include newer frames that
were rejected by the lamp model check.
Use `mesh.mesh_states` to inspect the original `MeshStatusFrame`.
Use `await lamp.request_status()` to send a fresh query separately.

See [Lamp status values](ADVERTISEMENT_API.md#lamp-status-values) for the
interpreted fields and native value conversions.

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

`result.response_time` is the duration in seconds from completion of the GATT
write (the same origin as the reply deadline) to receipt of the matching
notification. It is `0.0` if the reply was captured before the write finished,
and `None` when no reply was returned or for paired schedule operations, which
have no single response time. Negative device acknowledgements retain their
measured response time. The value excludes queueing, the GATT write itself and
subsequent caller resumption. It does not impose a new deadline or prove
causality: applications may independently evaluate the timing of a reply.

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

The [operation table](#observable-contracts-for-public-convenience-operations)
identifies the methods with device replies. See the relevant feature page for
validation, payloads, response codes and multi-part or readback rules:
[mesh groups](MESH_GROUP_BEHAVIOR.md), [lighting and power-cut](LIGHTING_BEHAVIOR.md),
[scheduled routines and device time](ROUTINE_BEHAVIOR.md), and
[PIR](PIR_BEHAVIOR.md).

## Explicit response tracking

`send(frame)` encrypts the frame with the session key and performs one GATT
write after mesh login. It does not wait for a device response. `send_and_track_reply(frame, opcode, target=None, routine=None,
timeout=15, factory=False)` creates a `Receipt` and writes once. It arms the
observation before the actual GATT write, so early responses are captured.
`await receipt.wait()` returns an `ExtendedNotification | None` or propagates
connection failure or `DeviceMappingChanged`. `wait(timeout=...)` may **shorten** but never extend the
original answer window. Call `wait()` before the original deadline: after
that deadline it returns `None` even if a reply was already captured (unless
a connection or mapping error must be propagated). Use one waiter per receipt. A timeout or cancellation
of an active wait ends response tracking for the receipt, including for any
other caller waiting on it. Calling `wait()` again cannot capture a response
that arrives after tracking ends. A mapping-invalidated receipt is an exception:
its response is no longer deliverable, but its selector remains reserved until
the original deadline; see [mapping updates](#device-identities-and-mapping-updates).
Deadlines begin after the completed GATT write.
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

For direct-device setup, credentials, the high-level `provision()` method
and the individual protocol steps, see [Provisioning](PROVISIONING.md).
Its [timeouts and cleanup](PROVISIONING.md#timeouts-and-incomplete-attempts)
are separate from ordinary addressed response windows.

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
| `set_pir_settings()` | One unaddressed 0x11 config write (PirSettings or PirWritePart) | None | `None` after write |
| `set_pir_target_group()` | Experimental local 0x0F single-destination write; not lamp membership or provisioning | None | `None` after write |
| `set_quiet_mode()` | One 0x40 write. See [Quiet Mode](LIGHTING_BEHAVIOR.md#quiet-mode) for the enable parameter. | None (0x40 notifications are not matched to individual writes) | `None` after write |
| `set_time()` | One 0x30 clock write | None | `None` after write |
| `set_time_with_timezone()` | One 0x29 time-rule write | 0x29 | `Result[Time29Ack]` |
| `write_time_with_timezone()` | One 0x29 time-rule write | None | `None` after write |
| `set_mesh_credentials()` | Pair04/05 credential writes | None. Use `read_pair_response()` to check Pair07 | `None` after writes |
| `set_network_parameters()` | One 0x03 network-parameter write | None | `None` after write |
| `set_network_key()` | One 0x04 key write | None | `None` after write |
| `provision()` | [Direct-device enrollment](PROVISIONING.md#provisioning-a-device) | Pair07 read and standard completion notification | `ProvisioningResult(completed, mesh_id)`; see [response handling](PROVISIONING.md#response-handling) |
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
| `read_pir_target_group()` | Experimental local 0x10 single-destination read; not lamp membership | Unaddressed 0x10 | `Result[int]` (raw group) |
| `read_pair_response()` | One Pair1914 characteristic read | GATT read, not a notification | Raw `bytes`; GATT failure propagates |

For group backup and readback limitations, see [Mesh groups](MESH_GROUP_BEHAVIOR.md#direct-and-indirect-communication).

For ordinary reply-tracking methods, `timeout` must be positive and finite;
the default is 15 seconds. See [explicit response tracking](#explicit-response-tracking)
for the timing origin, [routine access](ROUTINE_BEHAVIOR.md#single-part-configuration-access)
and [device time](ROUTINE_BEHAVIOR.md#clock-writes) for their additional limits,
and [provisioning](PROVISIONING.md#timeouts-and-incomplete-attempts) for its
independent timeout.

## Error and concurrency policy

Only one independent `ESPHomeProxy` context can be active per process.
Run the standalone proxy in its own process because `habluetooth` also changes process-wide Bleak references.
In Home Assistant, use its Bluetooth manager. Transport ownership does not coordinate
independent clients using the same lamp through the same proxy.
Multiple mesh sessions can use that context. Their GATT locks are separate by default.
A convenience operation waiting for a session lock raises `ConnectionLost` if
its original connection closes or is replaced before it can send. A later
time-program part also uses the original connection. For individual destinations,
`DeviceMappingChanged` rejects an obsolete target independently of link health;
see [mapping updates](#device-identities-and-mapping-updates).

Invalid inputs are rejected before write where possible. Bluetooth/GATT errors
propagate; a missing protocol response is *not* equivalent to a failed GATT
write. Cancellation remains cancellation. One GATT link serializes its actual
writes, but replies may be addressed ambiguously. A successful write confirms
the GATT operation. To check a setting on the device, read it back when the
corresponding read operation is available.


## Immutable configuration editing

Configuration values are protocol data; pure editors do not send commands.
Use the editor for the corresponding wire format, preserving unspecified
fields where supported, then explicitly submit a write. Read back the stored
configuration when available. Matching settings, a device acknowledgement
and execution of a light action are separate observations.

- [Routine configuration editing and comparison](ROUTINE_BEHAVIOR.md#immutable-configuration-editing)
- [Power-cut scene editing](LIGHTING_BEHAVIOR.md#editing-and-comparing-stored-scenes)
- [PIR configuration editing and byte-exact comparison](PIR_BEHAVIOR.md#editing-and-readback)

For byte-exact PIR writes, `PirWritePart.matches(readback)` compares all nine
original settings bytes. It does not request the readback or replace the
caller's successful-read and direct-device checks. PIR reads use individual
reply windows; the local target-group and addressed settings/luminosity
responses do not identify their source device or transaction. A successful
readback is not proof of persistent flash storage or freshness beyond the
correlation limits of the protocol. See [PIR requests and replies](PIR_BEHAVIOR.md#requests-and-replies)
and [direct access versus lamp gateways](PIR_BEHAVIOR.md#direct-access-versus-lamp-gateways).
