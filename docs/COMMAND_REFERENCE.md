# Command reference

The signatures below show public call arguments. Some type annotations and
internal arguments are omitted for readability. See [Python API](PYTHON_API.md)
for response and timeout contracts, and [Provisioning](PROVISIONING.md) for
device enrollment. The pure codecs build or decode bytes without BLE I/O.
Lighting ranges, units and fade limits are in [Lighting behavior](LIGHTING_BEHAVIOR.md#value-ranges).

## Address validation

| Function | Meaning |
| --- | --- |
| `awox.is_valid_unicast_mesh_id(value: object) -> bool` | Check an individual device ID. Rejects non-integers, factory ID `0`, group addresses `0x8000`–`0x80FF`, and broadcast `0xFFFF`. |
| `awox.is_valid_group_address(value: object) -> bool` | Check an ordinary group address (`0x8000`–`0x80FF`); rejects non-integers. |
| `awox.MAX_LAMP_GROUPS` | Maximum supported membership-list entries (7). |
| `awox.validate_lamp_groups(addresses) -> tuple[int, ...]` | Return the validated, ordered, immutable desired membership list. Rejects invalid addresses, duplicates and more than seven entries. No I/O. |

## Session and targets

Ordinary reads and ACK-waiting setters return `Result[T]` (`success`, `response`, `response_time`).
See [uniform results](PYTHON_API.md#uniform-results-for-device-requests).
Raw receipt and send-only operations are also available; see [Provisioning](PROVISIONING.md) for direct-device setup.

### AwoXMeshSession

`AwoXMeshSession(transport_factory, credentials, devices=None, *, device_models=None, on_status=None, on_mesh_status=None, on_notification=None, on_device_identity=None, on_disconnect=None, status_max_age=None, direct_factory=False)` creates a session without connecting. `direct_factory=True` enables explicitly scoped address-zero operations; use a direct connection and the mapping described in [Provisioning](PROVISIONING.md#direct-address-zero-sessions).

`CredentialsRejected` indicates pairing response 0x0E. `DeviceMappingChanged` indicates an obsolete individual target or operation; both are ValueError subclasses.

| Method | Meaning |
| --- | --- |
| `broadcast(self) -> 'MeshTarget'` | Explicit FFFF write target; never aggregates received status. |
| `connect(self, *, timeout: 'float' = 30.0) -> 'None'` | Perform a single BLE/session/login attempt; propagate actual failures. |
| `disconnect(self, *, wait_for_cleanup: bool = False) -> None` | Interrupt any in-progress connect and close the session. Set `wait_for_cleanup=True` to also wait for pending cleanup. |
| `update_device_mapping(self, devices, *, device_models=None) -> None` | Replace all registered identities and metadata on the owning event loop without reconnecting; invalidate changed targets, pending operations and caches while preserving unaffected operations. See [identity observations](PYTHON_API.md#device-identities-and-mapping-updates). |
| `get_status(self, mesh_id, zone=None)` | Return a cached lamp status while connected, subject to the age filter. |
| `group(self, destination: 'int') -> 'MeshTarget'` | Explicit non-lamp target; address classification is caller-owned. |
| `lamp(self, mesh_id: 'int') -> 'Lamp'` | Return a target for an individually registered mesh ID. |
| `provision(self, mesh_id: 'int', settings: 'provisioning.ProvisioningSettings', *, groups: 'list[int] \| tuple[int, ...] \| None' = None, timeout: 'float' = 20.0, provisioning_byte: 'int \| None' = None, disconnect_timeout: 'float \| None' = None) -> 'provisioning.ProvisioningResult'` | Direct setup: optional 0x0C, Pair04/05, Pair07, then 0x03/0x04 and 0x83 observation on the standard path. `timeout` bounds the final reply window; `disconnect_timeout` optionally bounds the cleanup wait. |
| `read_dawn_simulator(self, destination, *, timeout: 'float' = 15.0)` | Read-only 0x35 routines 7 and (if valid first reply) 8. |
| `read_mesh_groups(self, destination, *, timeout=15.0)` | Read the current membership list once; only status 0 succeeds. Negative replies preserve their decoded payload. |
| `read_nightlight(self, destination, *, timeout: 'float' = 15.0)` | Read-only 0x35 routines 5 and (if valid first reply) 6. |
| `read_pair_response(self)` | Read the current connection's Pair1914 response. |
| `read_pir_luminosity_raw(self, destination, *, timeout=15.0)` | 0x13 addressed query; returns `Result[int]` (raw 0..255, not lux). |
| `read_pir_target_group(self, *, timeout=15.0)` | One firmware-derived local 0x10 candidate; Result[int]. Not hardware validated. |
| `read_pir_settings(self, destination, *, timeout=15.0)` | 0x12 addressed query; reply has no source address or request ID. |
| `read_power_cut_mode(self, destination, *, timeout=15.0)` | Read a stored configuration on this *current* mesh connection. |
| `read_presence_simulator(self, destination, *, timeout=15.0)` | Read-only 0x3C presence simulator, routine 1, once. |
| `read_program(self, destination, *, slot: int = 1, timeout: 'float' = 15.0)` | Read one program slot (0x35, routine 3 or 4). |
| `read_schedule_part(self, destination, routine_id, *, timeout=15.0)` | Request one specified 0x35 routine and decode its response, if received. |
| `read_status(self, mesh_id, *, timeout=15.0)` | Send one addressed 0x0A request and wait for a new status observation. |
| `read_timer(self, destination, *, timeout: 'float' = 15.0)` | Read-only countdown timer (0x35, routine 2), once. |
| `remove_from_mesh(self, destination)` | One explicit kick-out of a registered device; no retry or readback. |
| `request_status(self, destination)` | Write one 0x0A status request to an explicit mesh destination (zero only in a direct factory session). |
| `send(self, frame: 'ExtendedCommand')` | Send one caller-built frame without waiting for a device response. |
| `send_and_track_reply(self, frame, opcode, *, target=None, routine=None, timeout=15.0, factory=False) -> 'Receipt'` | Send once and retain a bounded response window without awaiting it. |
| `set_dawn_simulator(self, destination, start, end, *, timeout: 'float' = 15.0)` | Write routines 7/8; MAY change persistent lamp automation. |
| `set_dual_zone_brightness_percent(self, destination, zone, percent) -> 'None'` | Write a dual-zone brightness percentage using the existing encoder. |
| `set_dual_zone_brightness_raw(self, destination, zone, level) -> 'None'` | Write a dual-zone brightness value in the encoder's native range. |
| `set_dual_zone_hs(destination, zone, hue_degrees, saturation_percent)` | Set zone hue in degrees and saturation in percent. |
| `set_dual_zone_hs_raw(self, destination, zone, hue_raw, saturation_raw) -> 'None'` | Send dual-zone native hue and saturation values without RGB conversion. |
| `set_dual_zone_color_temperature_kelvin(self, destination, zone, kelvin) -> 'None'` | Convert Kelvin to mired and send one dual-zone temperature command. |
| `set_dual_zone_color_temperature_mired(self, destination, zone, mired) -> 'None'` | Send a dual-zone temperature command using a mired value directly. |
| `set_dual_zone_color_temperature_percent(destination, zone, percent, *, temperature_range_kelvin=None)` | Convert warmth to mired and send one zone command. |
| `set_dual_zone_power(self, destination: 'int', zone: 'int', enabled: 'bool') -> 'None'` | Write dual-zone power using a Boolean on/off value. |
| `set_dual_zone_rgb(self, destination, zone, red, green, blue) -> 'None'` | Convert RGB to the dual-zone native color representation and send once. |
| `set_mesh_credentials(self, name: str \| bytes, password: str \| bytes) -> None` | Write the supplied mesh name and password to the current connection. |
| `set_mesh_groups(self, destination: 'int', addresses, *, timeout: 'float' = 15.0) -> 'Result[groups.MeshGroupSetResponse]'` | Replace memberships and return the addressed 0x0C ACK, if observed. See [Provisioning](PROVISIONING.md#factory-group-acknowledgement) for the explicit factory exception. |
| `set_network_key(self, key)` | Send one encoded network-key frame. |
| `set_network_parameters(self, settings)` | Send the network parameter frame from ProvisioningSettings. |
| `set_nightlight(self, destination, start, end, *, timeout: 'float' = 15.0)` | Write routines 5/6; ONLY continue on the device's 0x99 reply. |
| `set_pir_settings(self, settings)` | Send one unaddressed 0x11; accepts PirSettings or byte-exact PirWritePart. No tracked ACK. |
| `set_pir_target_group(self, group_address)` | One firmware-derived local 0x0F group LE16 write candidate; no tracked ACK. Not hardware validated. |
| `set_power_cut_mode(self, destination, mode, scene=None, *, timeout: 'float' = 15.0) -> 'Result[power_cut.PowerCutSetResponse]'` | Write 0x42, await the matching ACK and return its decoded result. |
| `set_presence_simulator(self, destination, settings, *, timeout: 'float' = 15.0) -> 'Result[presence.PresenceSetResponse]'` | One original 0x3B configuration write; no automatic recovery. |
| `set_program(self, destination, settings, *, slot: int = 1, timeout: 'float' = 15.0)` | Write one program slot (0x33, routine 3 or 4) and await its ACK. |
| `set_quiet_mode(self, destination, *, action, enabled, parameter=30)` | Send one Quiet Mode command. When enabling, `parameter` is the duration in seconds. A 0x40 notification is not a correlated ACK. |
| `set_schedule_part(self, destination, part) -> 'None'` | One raw 0x33 schedule write; the caller owns any follow-up. |
| `set_time(self, unix_milliseconds, offset_seconds)` | Explicit one-shot 0x30 time write for this MESH SESSION. |
| `set_time_with_timezone(self, unix_milliseconds, posix_rule, *, timeout: 'float' = 15.0) -> 'Result[clock.Time29Ack]'` | Send 0x29 and wait for the device status, but never sync 0x30 automatically. |
| `set_timer(self, destination, settings, *, timeout: 'float' = 15.0)` | Write exactly one 0x33 timer routine 2; possible persistent change. |
| `write_mesh_groups(self, destination: 'int', addresses) -> 'None'` | Replace group list once, without an acknowledgement wait. |
| `write_power_cut_mode(self, destination, mode, scene=None) -> 'None'` | Write one 0x42 mode without an ACK wait. |
| `write_timer(self, destination, settings) -> None` | Send timer routine 2 without waiting for a device ACK. |
| `write_program(self, destination, settings, *, slot: int = 1) -> None` | Send one program slot without waiting for a device ACK. |
| `write_presence_simulator(self, destination, settings) -> 'None'` | Send one 0x3B presence configuration without awaiting a device ACK. |
| `write_time_with_timezone(self, unix_milliseconds: int, posix_rule: str) -> None` | Send one 0x29 time and timezone write without waiting for a device reply. |

### Lamp

`get_status(zone: int | None = None) -> LampStatus | None` reads cached status.
Omit `zone` for the main state, or use zone 0 or 1 for a Dual Zone model
registered via `device_models`. Dual-Zone setters also accept integer zones
0 and 1. Zone 1 exposes power, brightness and white temperature.
Missing or expired observations return `None`. Use
`request_status()` to send a query separately.

| Method | Meaning |
| --- | --- |
| `read_dawn_simulator(self, *, timeout: 'float' = 15.0)` | Read-only 0x35 routines 7 and (if valid first reply) 8. |
| `read_mesh_groups(self, *, timeout=15.0)` | Read group membership with one addressed 0x08 query. Use a direct connection for backups or before writing membership back. |
| `read_nightlight(self, *, timeout: 'float' = 15.0)` | Read-only 0x35 routines 5 and (if valid first reply) 6. |
| `read_pir_luminosity_raw(self, *, timeout: 'float' = 15.0)` | Compatibility wrapper for the last raw PIR luminosity level (0..255), not lux; direct PIR connection required. |
| `read_pir_settings(self, *, timeout: 'float' = 15.0)` | Compatibility wrapper for an addressed PIR read; use the intended direct PIR connection, not a lamp gateway. |
| `read_power_cut_mode(self, *, timeout=15.0)` | Read the stored power-cut mode, without changing the setting. |
| `read_presence_simulator(self, *, timeout=15.0)` | Read-only 0x3C presence simulator, routine 1, once. |
| `read_program(self, *, slot: int = 1, timeout: 'float' = 15.0)` | Read one program slot (0x35, routine 3 or 4). |
| `read_schedule_part(self, routine_id, *, timeout=15.0)` | Read one selected schedule routine without reading its companion routine. |
| `read_status(self, *, timeout=15.0)` | Query this lamp once and wait for a fresh status notification. |
| `request_status(self) -> None` | Send one 0x0A query for this lamp. Observe responses via the status cache or callback. |
| `read_timer(self, *, timeout: 'float' = 15.0)` | Read-only countdown timer (0x35, routine 2), once. |
| `recall_scene(self, index: 'int') -> 'None'` | Recall native scene index 0..255 (selector 05), one write. |
| `save_scene(self, index: 'int') -> 'None'` | Save current state to native scene index 0..255 (selector 04). |
| `set_brightness_percent(self, percent: 'int', *, transition_ms: int = 200) -> 'None'` | Set 0..100%; transition is in milliseconds (default 200). |
| `set_brightness_raw(self, level: 'int', *, transition_ms: int = 200) -> 'None'` | Send native brightness 1..255; transition in milliseconds (default 200). |
| `set_candle_mode(self, enabled: 'bool') -> 'None'` | one effect write, no automatic power-on. |
| `set_color_cycle(self, enabled: 'bool') -> 'None'` | one start/stop write, no implicit extras. |
| `set_hs(hue_degrees, saturation_percent, *, transition_ms=200)` | Set hue in degrees and saturation in percent. |
| `set_hs_raw(self, hue_raw: 'int', saturation_raw: 'int', *, transition_ms: int = 200) -> 'None'` | Set raw hue and saturation; transition in milliseconds (default 200). |
| `set_color_temperature_kelvin(self, kelvin: 'int', *, transition_ms: int = 200) -> 'None'` | Set Kelvin; transition in milliseconds (default 200). |
| `set_color_temperature_mired(self, mired: 'int', *, transition_ms: int = 200) -> 'None'` | Send 153..454 mired; transition in milliseconds (default 200). |
| `set_color_temperature_percent(percent, *, temperature_range_kelvin=None, transition_ms=200)` | Warmth 0–100%; default 153–454 mired or explicit Kelvin bounds. |
| `set_dawn_simulator(self, start, end, *, timeout: 'float' = 15.0)` | Write routines 7/8; MAY change persistent lamp automation. |
| `set_dual_zone_brightness_percent(self, zone: 'int', percent: 'int') -> 'None'` | Set brightness percentage for a selected lamp zone. |
| `set_dual_zone_brightness_raw(self, zone: 'int', level: 'int') -> 'None'` | Set a native brightness value for a selected lamp zone. |
| `set_dual_zone_hs(zone, hue_degrees, saturation_percent)` | Set zone hue in degrees and saturation in percent. |
| `set_dual_zone_hs_raw(self, zone: 'int', hue_raw: 'int', saturation_raw: 'int') -> 'None'` | Set native hue and saturation for a selected lamp zone. |
| `set_dual_zone_color_temperature_kelvin(self, zone: 'int', kelvin: 'int') -> 'None'` | Set Kelvin color temperature for a selected lamp zone. |
| `set_dual_zone_color_temperature_mired(self, zone: 'int', mired: 'int') -> 'None'` | Set mired color temperature for a selected lamp zone. |
| `set_dual_zone_color_temperature_percent(zone, percent, *, temperature_range_kelvin=None)` | Convert warmth to mired and send one zone command. |
| `set_dual_zone_power(self, zone: 'int', enabled: 'bool') -> 'None'` | Set on/off for one zone on this lamp. Raw state 2 remains low-level. |
| `set_dual_zone_rgb(self, zone: 'int', red: 'int', green: 'int', blue: 'int') -> 'None'` | Set RGB color for a selected lamp zone. |
| `set_mesh_groups(self, groups, *, timeout: 'float' = 15.0)` | Replace all lamp memberships with one 0x0C command (0–7 distinct native addresses). |
| `set_nightlight(self, start, end, *, timeout: 'float' = 15.0)` | Write routines 5/6; ONLY continue on the device's 0x99 reply. |
| `set_power(self, enabled: 'bool') -> 'None'` | Send exactly one on/off control; never wait for a device ACK. |
| `set_power_cut_mode(self, mode, scene=None, *, timeout: 'float' = 15.0)` | Save a power-cut setting with one 0x42 command and await its ACK. |
| `set_presence_simulator(self, settings, *, timeout: 'float' = 15.0)` | One original 0x3B configuration write; no automatic recovery. |
| `set_program(self, settings, *, slot: int = 1, timeout: 'float' = 15.0)` | Write one program slot (0x33, routine 3 or 4) and await its ACK. |
| `set_rgb(self, red: 'int', green: 'int', blue: 'int', *, transition_ms: int = 200) -> 'None'` | Set RGB; transition is in milliseconds (default 200). |
| `set_schedule_part(self, part) -> 'None'` | Write a single schedule part, without waiting or continuing a pair. |
| `set_timer(self, settings, *, timeout: 'float' = 15.0)` | Write exactly one 0x33 timer routine 2; possible persistent change. |
| `write_mesh_groups(self, groups) -> 'None'` | Replace the validated lamp membership list without waiting for a device reply. |
| `write_power_cut_mode(self, mode, scene=None) -> 'None'` | Send one power-cut-mode write without waiting for the 0x42 reply. |
| `write_timer(self, settings) -> None` | Send timer routine 2 without waiting for a device ACK. |
| `write_program(self, settings, *, slot: int = 1) -> None` | Send one program slot without waiting for a device ACK. |
| `write_presence_simulator(self, settings) -> 'None'` | Send one 0x3B presence setting without waiting for an ACK. |

### MeshTarget

| Method | Meaning |
| --- | --- |
| `recall_scene(self, index: 'int') -> 'None'` | Recall native scene index 0..255 (selector 05), one write. |
| `save_scene(self, index: 'int') -> 'None'` | Save current state to native scene index 0..255 (selector 04). |
| `set_brightness_percent(self, percent: 'int', *, transition_ms: int = 200) -> 'None'` | Set 0..100%; transition is in milliseconds (default 200). |
| `set_brightness_raw(self, level: 'int', *, transition_ms: int = 200) -> 'None'` | Send native brightness 1..255; transition in milliseconds (default 200). |
| `set_candle_mode(self, enabled: 'bool') -> 'None'` | one effect write, no automatic power-on. |
| `set_color_cycle(self, enabled: 'bool') -> 'None'` | one start/stop write, no implicit extras. |
| `set_hs(hue_degrees, saturation_percent, *, transition_ms=200)` | Set hue in degrees and saturation in percent. |
| `set_hs_raw(self, hue_raw: 'int', saturation_raw: 'int', *, transition_ms: int = 200) -> 'None'` | Set raw hue and saturation; transition in milliseconds (default 200). |
| `set_color_temperature_kelvin(self, kelvin: 'int', *, transition_ms: int = 200) -> 'None'` | Set Kelvin; transition in milliseconds (default 200). |
| `set_color_temperature_mired(self, mired: 'int', *, transition_ms: int = 200) -> 'None'` | Send 153..454 mired; transition in milliseconds (default 200). |
| `set_color_temperature_percent(percent, *, temperature_range_kelvin=None, transition_ms=200)` | Warmth 0–100%; default 153–454 mired or explicit Kelvin bounds. |
| `set_power(self, enabled: 'bool') -> 'None'` | Send exactly one on/off control; never wait for a device ACK. |
| `set_rgb(self, red: 'int', green: 'int', blue: 'int', *, transition_ms: int = 200) -> 'None'` | Set RGB; transition is in milliseconds (default 200). |

### Receipt

| Method | Meaning |
| --- | --- |
| `wait(self, *, timeout=None)` | Return the captured notification or None within the remaining window. Use one waiter per receipt. A timeout or cancellation of an active wait ends tracking. |

### ESPHomeProxy

| Method | Meaning |
| --- | --- |
| `create_transport(self, mac: 'str') -> 'ESPHomeNoCCCDTransport'` | Look up a CONNECTABLE advertisement from this proxy, no OS scan. |
| `get_advertisement(self, mac: 'str') -> 'AdvertisementRecord \| None'` | Return the last received/observed advertisement, without BLE I/O. |
| `on_advertisement(self, callback: 'Callable[[DiscoveredDevice], None]') -> 'Callable[[], None]'` | Subscribe to incoming proxy advertisement events, returns unsubscribe. |
| `scan_mesh_devices(self, duration: 'float' = 6.5)` | Discover AwoX advertisements received by this ESPHome proxy. |

### Bluetooth transports

| Method | Meaning |
| --- | --- |
| `get_mtu_size(self) -> int \| None` | Read the current ATT MTU on `BleakGattTransport` or `ESPHomeNoCCCDTransport`. Returns `None` when the value is unavailable. Direct BlueZ callers must discover services first. |

## frames

See [Protocol format](PROTOCOL_FORMAT.md).

| Function | Meaning |
| --- | --- |
| `addressed_query(destination: 'int', opcode: 'int', suffix: 'bytes' = b'') -> 'ExtendedCommand'` | Build one query with an explicit little-endian 16-bit destination. |
| `build_control(session_key: 'bytes', mesh_id: 'int', opcode: 'tuple[int, int]', payload: 'bytes' = b'') -> 'bytes'` | Build a control command for a known, device-specific mesh id. |
| `build_query(session_key: 'bytes', opcode: 'int', payload: 'bytes' = b'') -> 'bytes'` | Example: 0A + FFFF is the observed, broadcast, READ-ONLY status request. |
| `control(destination: 'int', command_le: 'bytes', payload: 'bytes') -> 'ExtendedCommand'` | Build a control frame, preserving the reversed argument convention. |
| `control_frame(destination_le: 'bytes', command_le: 'bytes', payload: 'bytes' = b'') -> 'bytes'` | Build a plaintext control frame using the reversed two-byte address and command arguments. |
| `crc8(data: 'bytes') -> 'int'` | Reflected CRC-8, table-free form using 0x6C (initial state zero). |
| `decode_notification(session_key: 'bytes', packet: 'bytes') -> 'ExtendedNotification'` | Decrypt a receive envelope; payload interpretation belongs to codecs. |
| `encrypt_frame(session_key: 'bytes', frame: 'bytes') -> 'bytes'` | Keep flag; ATT-encrypt padded bytes1:17; keep tail unchanged. |
| `open_frame(session_key: 'bytes', packet: 'bytes') -> 'DecodedFrame'` | Decode and CRC-check a captured command packet; no source authentication. |
| `query_frame(payload: 'bytes') -> 'bytes'` | 02 \|\| CRC8(length \|\| payload) \|\| length \|\| payload. |
| `seal_frame(session_key: 'bytes', flag: 'int', body: 'bytes') -> 'bytes'` | Encrypt first 16 bytes incl. CRC; append remaining data without encryption. |
| `transform_extended_packet(packet: 'bytes \| bytearray \| memoryview', material: 'bytes', att_transform: 'AttTransform' = aes_att_encryption) -> 'bytes'` | Leave opcode and tail unchanged; transform padded first block. |

## authentication

See [Login and ATT transform](PROTOCOL_FORMAT.md#login-and-att-transform).

| Function | Meaning |
| --- | --- |
| `derive_session_key(name: 'str \| bytes', password: 'str \| bytes', client_random: 'bytes', response: 'bytes') -> 'bytes'` | Derive 16-byte session key after a success response, no tag authentication. |
| `login_request(name: 'str \| bytes', password: 'str \| bytes', client_random: 'bytes') -> 'bytes'` | 17-byte ATT login request (0C \| random8 \| encrypted proof8). |
| `network_update_packets(session_key: 'bytes', name: 'bytes', password: 'bytes') -> 'tuple[bytes, bytes]'` | Build two Pair1914 packets (04/05). |

## lighting

See [Lighting behavior](LIGHTING_BEHAVIOR.md).

| Function | Meaning |
| --- | --- |
| `brightness_native_from_percent(percent: 'int') -> 'int'` | Convert 0..100% to the app slider range [2, 254] (half-up). |
| `brightness_payload_native(level: 'int', *, transition_ms: int = 200) -> 'bytes'` | Encode brightness with transition in milliseconds (default 200 ms). |
| `build_brightness_native(session_key: 'bytes', mesh_id: 'int', level: 'int', *, transition_ms: int = 200) -> 'bytes'` | Create encrypted brightness command; transition in milliseconds. |
| `build_brightness_percent(session_key: 'bytes', mesh_id: 'int', percent: 'int', *, transition_ms: int = 200) -> 'bytes'` |  Build one brightness frame using the existing 0..100% conversion. |
| `build_candle_command(session_key: 'bytes', mesh_id: 'int', enabled: 'bool') -> 'bytes'` | 08 00 / 10 (01 or 00) 01; one addressed frame. |
| `build_color_cycle_command(session_key: 'bytes', mesh_id: 'int', enabled: 'bool') -> 'bytes'` | Control opcode 00 03, 41=start / 47=stop. |
| `build_color_native(session_key: 'bytes', mesh_id: 'int', hue: 'int', saturation: 'int', *, transition_ms: int = 200) -> 'bytes'` | Build one colour command, transition in milliseconds; no I/O. |
| `build_color_rgb(session_key: 'bytes', mesh_id: 'int', r: 'int', g: 'int', b: 'int', *, transition_ms: int = 200) -> 'bytes'` | Build an RGB colour frame; brightness is not sent. |
| `build_power_command(session_key: 'bytes', mesh_id: 'int', on: 'bool') -> 'bytes'` | Create one recorded 17-byte device power frame, no Bluetooth I/O. |
| `build_temperature_kelvin(session_key: 'bytes', mesh_id: 'int', kelvin: 'int', *, transition_ms: int = 200) -> 'bytes'` |  Build one white-temperature frame after converting Kelvin to mired. |
| `build_temperature_mired(session_key: 'bytes', mesh_id: 'int', mired: 'int', *, transition_ms: int = 200) -> 'bytes'` | Create encrypted white-temperature command; transition in milliseconds. |
| `build_temperature_percent(session_key, mesh_id, percent, *, temperature_range_kelvin=None, transition_ms=200)` | Build the equivalent percentage-based white-temperature frame. |
| `color_hsv(destination: 'int', hue: 'float', saturation: 'float', *, transition_ms: int = 200) -> 'ExtendedCommand'` | Build the HSV command with transition in milliseconds (default 200). |
| `color_payload_native(hue: 'int', saturation: 'int', *, transition_ms: int = 200) -> 'bytes'` | Encode native HSV; transition in milliseconds (default 200). |
| `dual_zone_brightness(destination: 'int', zone: 'int', percent: 'int') -> 'ExtendedCommand'` |  Encode the existing dual-zone brightness percentage as a frame. |
| `dual_zone_color(destination: 'int', zone: 'int', red: 'int', green: 'int', blue: 'int') -> 'ExtendedCommand'` |  Encode RGB as one dual-zone color frame. |
| `dual_zone_brightness_native(destination: int, zone: int, level: int) -> ExtendedCommand` | Build a Dual-Zone brightness frame using native values 1–255. |
| `dual_zone_color_native(destination: int, zone: int, hue: int, saturation: int) -> ExtendedCommand` | Build a Dual-Zone color frame with hue 0–254 and saturation 0–255. |
| `dual_zone_power(destination: 'int', state: 'int', zone: 'int') -> 'ExtendedCommand'` | Raw state 0,1,2; state 2 has no established 'toggle' meaning. |
| `dual_zone_temperature(destination, zone, percent, *, temperature_range_kelvin=None) -> 'ExtendedCommand'` |  Encode the original percentage-based dual-zone temperature frame. |
| `dual_zone_temperature_mired(destination: int, zone: int, mired: int) -> ExtendedCommand` | Build a Dual-Zone white-temperature frame using 153–454 mired. |
| `decode_light_settings(raw) -> LightSettings` | Decode exactly four unencrypted light configuration bytes and retain the original bytes. |
| `hs_to_native(hue_degrees, saturation_percent) -> tuple[int, int]` | Encode the same raw hue and saturation as `set_hs()`. |
| `hsv_to_native(hue: 'float', saturation: 'float') -> 'tuple[int, int]'` | Android HSV floats -> native hue/saturation, with float32 truncation. |
| `mired_from_kelvin(kelvin: 'int') -> 'int'` | Calculate approximate device mired from Kelvin (inverse scale). |
| `mired_from_percent(percent, *, temperature_range_kelvin=None)` | Convert warmth to mired; optional Kelvin bounds. |
| `percent_from_mired(mired, *, temperature_range_kelvin=None)` | Convert to rounded warmth percentage; clip to the selected scale. |
| `native_scene(destination: 'int', index: 'int', *, save: 'bool') -> 'ExtendedCommand'` | native 05 00, selectors 04=save / 05=recall. |
| `quiet_mode(destination: 'int', *, action: 'int', enabled: 'bool', parameter: 'int' = 30) -> 'ExtendedCommand'` | one 40 action targetLE enabled parameter query. |
| `rgb_to_native(r: 'int', g: 'int', b: 'int') -> 'tuple[int, int]'` | Convert 8-bit RGB to native hue and saturation using the Android HSV conversion. |
| `set(destination: 'int', property_name: 'str', value, *, transition_ms: int = 200) -> 'ExtendedCommand'` | Encode an immediate property write; transition in milliseconds. Legacy percentage properties clamp integer values to 0–100. |
| `temperature_payload_mired(mired: 'int', *, transition_ms: int = 200) -> 'bytes'` | Encode white temperature; transition is in milliseconds (default 200). |
| `transition_bytes(transition_ms: int = 200) -> 'bytes'` | Encode transition in milliseconds, little-endian 100-ms units. |

## Model metadata

See [Model metadata](DEVICE_FEATURES.md#model-metadata).

| Function | Behavior |
| --- | --- |
| `lookup_model_properties(name)` | Return the app descriptor tuple for a registered name, or `None`. |
| `lookup_models_by_code(model_lookup_code)` | Return all model entries matching the scanner-masked code, or an empty tuple. Pass `AdvertisementRecord.model_lookup_code`. |
| `registered_model_code(name)` | Return the raw two-byte descriptor code for a registered name, or `None`. |
| `AwoXModel.properties` | Return the app descriptor properties in their original order, including duplicates. |
| `AwoXModel.is_dual_zone` | Indicate whether the app descriptor defines Dual Zone controls. |
| `AwoXModel.zone_properties(zone)` | Return the app controls for zone 0 or 1, or `None` if unavailable. |
| `AwoXModel.fixed_white_picker_percent` | Return the app's fixed white-picker percentage, or `None`. |
| `AwoXModel.color_temperature_range_kelvin` | Return `(min_kelvin, max_kelvin)` for adjustable white. Use the documented model range when available or 2200–6500 K otherwise, including Dual Zone. Return `None` for fixed-white, RGBW and other devices without adjustable white. |
| `lookup_dual_zone_properties(name: str, zone: int) -> tuple[str, ...] \| None` | Return the APK controls for zone 0 or 1 of a known Dual Zone model. |
| `lookup_fixed_white_picker_percent(name: str) -> int \| None` | Return the APK's fixed white-picker setting in percent when known. |

## status

See [Advertisement and status decoding](ADVERTISEMENT_API.md#connected-mesh-status).

| Function | Meaning |
| --- | --- |
| `status_query(destination: int) -> ExtendedCommand` | Build one 0x0A status query for an individual target, group or broadcast. No write occurs until the caller sends the frame. |
| `parse_status_variant(notification, *, received_at=None)` | Structurally decode 0x80/0x82 into MeshStatusFrame, or None for unsupported or malformed frames. Identity matching is separate. |
| `status_mac_tail(mac: str) -> bytes` | Return the last four address bytes in compact status wire order; invalid MAC raises ValueError. |
| `matches_device_mac(observed_mac, expected_mac, *, full=True) -> bool` | Compare full MACs, or only their four-byte tails for compact status when explicitly requested. Malformed addresses never match. Not authentication. |

`StatusStore(devices, *, device_models=None, on_change=None, direct_factory=False)`
is an in-memory store for known identities. `observe(notification)` returns
the decoded lamp status (or None) and a change flag. `update(notification)`
returns a status only when it changed; `states`, `get(mesh_id)` and `clear()`
inspect or clear observations without device I/O. See [Status queries](PYTHON_API.md#status-queries).

## groups

See [Mesh groups](MESH_GROUP_BEHAVIOR.md).

Raw protocol codecs; see [Mesh groups](MESH_GROUP_BEHAVIOR.md) for membership behavior and the validated lamp API.

| Function | Meaning |
| --- | --- |
| `get_mesh_groups(destination: 'int') -> 'ExtendedCommand'` | read one device's group membership. |
| `parse_mesh_groups_get(decrypted_response: 'bytes') -> 'MeshGroupMembership'` | Decode status at byte 3, count at byte 4, IDs LE16 at 5+. `MeshGroupMembership.success` is true only for status 0; the status and raw reply are preserved. |
| `parse_mesh_groups_set_result(decrypted_response: 'bytes') -> 'MeshGroupSetResponse'` | address LE16 and raw result at byte 3. |
| `set_mesh_groups(destination: 'int', group_addresses) -> 'ExtendedCommand'` | replace a device's group-address list. |

## power_cut

See [Power-cut configuration](LIGHTING_BEHAVIOR.md#power-cut-configuration).

`PowerCutConfiguration.matches(mode, scene=None)` compares the requested mode and, for scene mode, the four native scene bytes.

| Function | Meaning |
| --- | --- |
| `parse_power_cut_get_mode(decrypted_response: 'bytes') -> 'PowerCutConfiguration'` | Parse a full decrypted 0x43 packet as the Android settings listener does. |
| `is_valid_power_cut_scene(scene) -> bool` | Check the four-byte scene layout and mode flag 01/03. Does not verify stored settings. |
| `parse_power_cut_set(decrypted_response: 'bytes') -> 'PowerCutSetResponse'` | Decode the complete 0x42 reply, including the device address, status code and raw response bytes. |
| `parse_power_cut_set_status(decrypted_response: 'bytes') -> 'str \| None'` | Decode only the documented 0x42 ACK status; preserve raw bytes upstream. |
| `power_cut_color_scene(brightness_percent: 'int', red: 'int', green: 'int', blue: 'int') -> 'bytes'` | Power-cut color scene selected from RGB: [03, brightness%, H, S]. |
| `power_cut_hs_scene(brightness_percent, hue_degrees, saturation_percent)` | Four scene bytes using the truncating color scale. |
| `power_cut_scene_with_changes(scene, *, brightness_percent=…, temperature_kelvin=…, temperature_mired=…, temperature_percent=…, temperature_range_kelvin=None, rgb=…, hs=…)` | Edit known stored scene bytes, preserving omitted fields and power-cut color truncation. |
| `power_cut_get_mode(destination: 'int') -> 'ExtendedCommand'` | CRC/length-framed 0x43 + address LE16; offline only. |
| `power_cut_set_mode(destination: 'int', mode: 'str', scene: 'bytes \| None' = None) -> 'ExtendedCommand'` | Opcode 0x42, address, four scene bytes, mode. |
| `power_cut_white_scene(brightness_percent, temperature_percent=…, *, temperature_kelvin=…, temperature_mired=…, temperature_range_kelvin=None) -> 'bytes'` | Four stored white-scene bytes. Supply exactly one temperature format; optional Kelvin bounds apply to percentage input only. |

## Stored routine builders

See [Routine editing](ROUTINE_BEHAVIOR.md#immutable-configuration-editing).

These builders prepare fields for a later schedule or presence write.

| Builder | Purpose |
| --- | --- |
| `routine_white_settings(brightness_percent, temperature_percent=…, *, temperature_kelvin=…, temperature_mired=…, temperature_range_kelvin=None, power_on, candle_enabled=False)` | Four stored white-light bytes. Supply one temperature format; default percentage scale 153–454 mired. Brightness `None` encodes `FF`. |
| `routine_color_settings(brightness_percent, red, green, blue, *, power_on, candle_enabled=False)` | Four stored color bytes. RGB is converted to hue and saturation with APK rounding. Brightness is supplied separately. |
| `routine_hs_settings(brightness_percent, hue_degrees, saturation_percent, *, power_on, candle_enabled=False)` | Four stored color bytes using the routine rounding rule. |
| `ScheduleWritePart.timer(minutes, light_fields, *, enabled, transition_minutes=0)` | Build new relative timer settings for routine 2; transition 0–63 minutes. |
| `ScheduleWritePart.clock(routine_id, hour, minute, light_fields, *, enabled, weekdays_mask=0, repeat=False, transition_minutes=0)` | Build new clock settings for program (3/4), nightlight (5/6) or dawn (7/8); transition 0–63 minutes. Sunday is weekday bit 0. |
| `ScheduleWritePart.from_read(part)` | Copy the ten setting bytes from a valid `SchedulePart`. For grouped read results, pass `start` or `end` separately. |
| `PresenceWritePart.create(light_fields, *, enabled, weekdays_mask=0, repeat=False, random_enabled=False)` | Build routine 1 with all 48 half-hour slots initially clear. Select them with `with_changes(slot_changes={index: enabled})`. |
| `PresenceWritePart.from_read(reading)` | Copy the setting bytes from a valid addressed `PresenceRead`. |

`ScheduleWritePart.with_changes(...)` and `PresenceWritePart.with_changes(...)` return new immutable settings values; omitted fields and unrelated bits remain unchanged. See [configuration editing](ROUTINE_BEHAVIOR.md#immutable-configuration-editing). A later encoder can
normalize protocol fields, such as time mode for timers and part markers for
paired writes. See [model-specific protocol features](DEVICE_FEATURES.md).

## schedule

See [Routine protocol layouts](ROUTINE_BEHAVIOR.md#protocol-layouts).

`SchedulePart.clock_time` returns valid clock-mode hour/minute or None (including the never-off marker). `ScheduleRead.complete` expresses whether the required valid routine parts were received. `ScheduleWritePart.configuration_bytes` returns the first nine of the ten setting bytes (excludes the transfer counter).

`ScheduleWritePart.matches(readback)` compares an immediate decoded readback. For paired routines, compare both parts. Disabled timers require an exact duration. Active timers allow the immediate readback tolerances described in [Scheduled routines](ROUTINE_BEHAVIOR.md#comparing-configuration-readbacks).

| Function | Meaning |
| --- | --- |
| `schedule_end_weekdays_mask(weekdays_mask, start_time, end_time)` | Return the seven-bit end mask for a finite window, rotating one day forward when the end time precedes the start. Pure helper; no I/O. |
| `schedule_routine_ids(property_name, *, slot=1) -> tuple[int, ...]` | Return native routine IDs in request order: timer 2, program 3/4, nightlight 5/6, dawn simulator 7/8. Invalid names or program slots raise ValueError. |
| `parse_schedule_read(decrypted_response: 'bytes') -> 'SchedulePart'` | Decode the addressed schedule fields or explicit read error; retain the raw reply. |
| `parse_schedule_set(decrypted_response: 'bytes') -> 'ScheduleSetResponse'` | Decode 0x33: address LE16, status, action, routine. |
| `schedule_get(destination: 'int', routine_id: 'int') -> 'ExtendedCommand'` | 35 + addressLE16 + routine ID (read only). |
| `schedule_set(destination: 'int', settings) -> 'ExtendedCommand'` | 33 + addressLE16 + exactly 10 fields. |

## presence

See [Presence settings](ROUTINE_BEHAVIOR.md#presence-settings-14-bytes).

`PresenceWritePart.configuration_bytes` returns the first thirteen of the fourteen setting bytes (excludes the transfer counter).

`PresenceWritePart.matches(readback)` compares a valid decoded readback while ignoring transfer counters.

| Function | Meaning |
| --- | --- |
| `parse_presence_read(decrypted_response: 'bytes') -> 'PresenceRead'` | Parse full 0x3C frame after ATT decryption (opcode included). |
| `parse_presence_set(decrypted_response: 'bytes') -> 'PresenceSetResponse'` | 3B addrLE16 status action routine. |
| `presence_get(destination: 'int') -> 'ExtendedCommand'` | 3C + addressLE16 + routine 01, read only. |
| `presence_set(destination: 'int', settings) -> 'ExtendedCommand'` | 3B + addressLE16 + 14 presence bytes. |

## pir

See [PIR configuration and luminosity](PIR_BEHAVIOR.md), including the
[direct connection requirements](PIR_BEHAVIOR.md#requests-and-replies).
The nominal timer constants `PIR_TIMEOUT_STEP_SECONDS` (10) and
`PIR_TIMEOUT_MAX_SECONDS` (2550) are also public.

`PirSettings.matches(readback)` compares the APK-encoded settings with the nine original readback bytes in `raw_settings`.
`PirWritePart.matches(readback)` instead compares all nine exact write bytes against those same original bytes, without re-encoding or I/O. The caller checks read success and device association.

| Function | Meaning |
| --- | --- |
| `decode_scene(mode: 'int', data: 'bytes', *, masked_white: 'bool' = True) -> 'SceneConfig'` | Decode a three-byte scene, with optional high-bit masking of white values. |
| `encode_scene(config: 'SceneConfig', *, schedule: 'bool' = False) -> 'bytes'` | Encode a three-byte scene; schedule mode limits encoding to white and HSV. |
| `pir_luminosity_get(destination: 'int') -> 'ExtendedCommand'` | 13 + destination LE16; reply is a raw byte, not lux. |
| `pir_settings_get(destination: 'int') -> 'ExtendedCommand'` | 12 + destination LE16; no settings are changed. |
| `pir_settings_set(settings)` | One unaddressed 11 + nine PIR configuration bytes, typed or byte-exact. |
| `PirWritePart(settings)` / `from_read(reading)` / `with_changes(...)` | Pure nine-byte write container; omitted fields preserved. |
| `PirWritePart.matches(readback: PirSettings \| None) -> bool` | Pure exact nine-byte comparison. False without original read bytes; no normalization or I/O. |
| `PirSceneFields(mode, fields)` | Immutable raw scene view with decoded packed field properties; not APK slider values. |
| `PirSettings.nightlight_wire` / `motion_wire` | Raw scene views from original read bytes, or None for new/edited settings. |
| `PirWritePart.nightlight_wire` / `motion_wire` | Raw scene views from the exact write bytes. |
| `pir_scene_with_changes(mode, scene_fields, **fields)` | Lossless raw field edits on a three-byte scene. |
| `AdvertisementRecord.epir_zm_battery_candidate_raw` | Experimental raw byte in matching EPIR-Zm advertisement layout; None elsewhere, not battery percentage (see [Advertisement API](ADVERTISEMENT_API.md#experimental-epir-zm-advertisement-field)). |
| `pir_target_group_get()`, `pir_target_group_set(group_address)`, `parse_pir_target_group(reply)` | Firmware-derived local 0x10/0x0F wire candidates, raw uint16 group. |
| `pir_timeout_seconds(raw)`, `pir_timeout_raw(seconds)` | Nominal duration conversion; raw zero unresolved. |
| `epir_zm_temperature_mired(raw)`, `epir_zm_temperature_raw(mired)` | Nominal white temperature wire conversion. |
| `epir_zm_brightness_percent(mode, raw)`, `epir_zm_brightness_raw(mode, percent)` | Regular nominal firmware level conversion. |
| `epir_zm_illuminance_zcl(raw)` | Known firmware ZCL table, invalid sentinel 0xFFFF. |

## clock

See [Clock writes](ROUTINE_BEHAVIOR.md#clock-writes).

| Function | Meaning |
| --- | --- |
| `build_time(unix_milliseconds: 'int', offset_seconds: 'int') -> 'ExtendedCommand'` | Build the 0x30 clock query. |
| `build_time_with_timezone(unix_milliseconds: 'int', posix_rule: 'str') -> 'ExtendedCommand'` | Build the 0x29 clock/timezone query. |
| `awox.parse_time29_ack(notification) -> Time29Ack` | Decode a 0x29 notification and retain its raw payload. |

## provisioning

See [Provisioning](PROVISIONING.md).

`ProvisioningSettings(credentials, network_key, channel=20, group_address=0)`
holds explicit destination network settings. `network_frame()` builds the
0x03 frame. `ProvisioningResult.completed` indicates observation of 0x83;
`mesh_id` is its raw reported address or None, not verified identity.

| Function | Meaning |
| --- | --- |
| `build_network_key(network_key: 'bytes') -> 'ExtendedCommand'` | 04 + exactly 16 key bytes + allocation-zero, no target ID. |
| `build_provision_network(channel: 'int', network_id: 'bytes', extended_network_id: 'bytes', *, group_address: 'int' = 0, reserved: 'int' = 0) -> 'ExtendedCommand'` | 03 + 1/2/8/2/2 bytes + final allocation-zero, no target ID. |
| `factory_credentials(mac: 'str', model_code: 'bytes', firmware: 'str', *, name: 'str' = 'unpaired') -> 'Credentials'` | Select or derive factory/default login credentials. |
| `remove_from_mesh(destination: 'int') -> 'ExtendedCommand'` | Explicit removal query, not a verified full factory reset. |

## timezone_rule

See [Timezone formatting](ROUTINE_BEHAVIOR.md#timezone-formatting).

| Function | Meaning |
| --- | --- |
| `is_valid_timezone_rule(value) -> bool` | Check the native 0x29 field: 1–30 printable non-space ASCII bytes. Does not validate POSIX grammar. |
| `apk_posix_offset(offset_seconds: 'int') -> 'str'` | Format a POSIX offset using the inverse sign of the GMT offset. |
| `apk_transition_time(seconds: 'int') -> 'str'` | Format transition time, preserving the negative-subhour convention. |
| `format_apk_dst_timezone(standard_name: 'str \| None', standard_offset_seconds: 'int', daylight_name: 'str \| None', start: 'AndroidTransitionRule', end: 'AndroidTransitionRule') -> 'str \| None'` | Format a daylight-saving rule using explicit transition inputs. |
| `format_apk_fixed_timezone(standard_offset_seconds: 'int', *, has_future_transition: 'bool' = False) -> 'str \| None'` | Format a fixed-offset rule when no future transition is present. |
| `format_apk_transition(rule: 'AndroidTransitionRule') -> 'str \| None'` | M- or J-rule, or None if not representable. |
