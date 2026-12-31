# Changelog

## [1.8.0] - 2026-12-31

**PIR settings and scenes**

- Add `PirWritePart` for byte-exact editing of the nine-byte PIR configuration. Start from a readback or supply a complete configuration. Partial edits preserve omitted fields, reserved bits and unknown scene modes. The existing `PirSettings` and `SceneConfig` APK codecs remain available.
- Expose the original nightlight and motion scene fields through immutable `PirSceneFields` views. Use `pir_scene_with_changes()` to edit packed fields without converting them through APK slider values.
- Add `PirWritePart.matches()` to compare all nine intended bytes with the original bytes of an explicit readback. A match establishes byte equality at the time of the read. It does not prove that the write caused the change or that the settings persisted.

**EPIR-Zm firmware findings**

- Add conversions for nominal motion timeout, white temperature, brightness and encoded ZCL illuminance. The luminosity query returns the last stored raw level. The ZCL lookup does not measure lux.
- Add experimental `read_pir_target_group()` (`0x10`) and `set_pir_target_group()` (`0x0F`) for the sensor's single destination. These commands are separate from lamp group membership and provisioning. The write has no tracked device acknowledgement.
- Expose `AdvertisementRecord.epir_zm_battery_candidate_raw` for the matching 29-byte EPIR-Zm layout with advertised firmware 3.0.2 and hardware 4.64. This experimental byte has no validated battery percentage mapping.
- Document direct sensor access in smartphone mode, replies without a source address and the limits of lamp gateways. PIR behavior still needs verification on physical hardware.

**Examples and tests**

- Update Example 19 to read by default and demonstrate an optional write followed by an explicit readback. Applications control verification and retries.
- Extend offline tests for packed fields, full configurations, exact comparisons, individual commands and the experimental advertisement field.

## [1.7.0] - 2026-12-27

**Provisioning and authentication**

- Expose explicit pairing response `0x0E` as `CredentialsRejected`, a `ValueError` subclass.
- Support explicitly scoped `direct_factory=True` sessions with one device at address zero, including lamp status queries, controls and acknowledged group writes. Accept direct factory group acknowledgements with source address zero or broadcast.
- Return the raw assigned address from the `0x83` provisioning completion payload in `ProvisioningResult.mesh_id` instead of looking for a separate `0x0B` notification. Completion does not establish a valid, unique device address or successful device operation.
- Add an optional `disconnect_timeout` to `provision()` to bound the cleanup wait independently of the completion-reply timeout. Retain connection ownership until cleanup finishes.
- Clarify and test full provisioning with unchanged credentials, the distinct `0xA0` branch, direct-device ownership and the absence of automatic retries or rollback.

**Device identity and session safety**

- Expose unfiltered structural status identity observations via `on_device_identity`, including unknown or conflicting identities, before applying configured device filters.
- Add live `update_device_mapping()` with atomic validation, selective cache invalidation and invalidation of obsolete individual target handles. Allow unrelated operations to continue during mapping changes.
- Protect queued writes and multi-command follow-ups from obsolete target mappings. Expose `DeviceMappingChanged` separately from transport loss; invalidate affected receipts without reusing their reply selectors before the original deadline.
- Handle mapping updates inside identity callbacks without publishing stale status, and validate individual addresses, model mappings and device identities consistently.
- Expose `status_mac_tail()` and `matches_device_mac()` for comparing transmitted MAC suffixes with known device addresses.

**Mesh groups**

- Expose `MAX_LAMP_GROUPS`, `is_valid_group_address()` and `validate_lamp_groups()`. Validate complete lamp membership lists for both acknowledged and send-only writes: zero to seven distinct addresses in `0x8000–0x80FF`, preserving order. Keep generic group-list codecs and raw response decoding unrestricted by lamp-specific limits.
- Expose the raw group-read `status_code` and `success` on `MeshGroupMembership`. Distinguish a successful empty membership list from a negative or missing response; preserve decoded addresses and status even when `Result.success` is false.

**Reply tracking and protocol helpers**

- Add `Result.response_time` in seconds from GATT write completion to matching reply capture. Report zero for replies captured during the write and `None` where no single reply time is available. Preserve existing timeout behavior.
- Expose `schedule_routine_ids()`, `SchedulePart.clock_time` and normalized `configuration_bytes` on schedule and presence write parts. Reuse these helpers for routine routing and configuration comparisons.
- Expose `is_valid_power_cut_scene()` and `is_valid_timezone_rule()`; reuse protocol validation for scene encoding and timezone formatting/encoding. Preserve unrecognized raw readback data.

**Documentation, examples and tests**

- Add dedicated protocol-format, lighting-behavior, mesh-group-behavior and PIR-behavior documentation. Reorganize and update the provisioning, routine, advertisement, device-feature, architecture, command-reference and Python API documentation to match the current implementation.
- Update the README files, API examples and inline documentation for group validation and read results, timezone validation, provisioning address handling, bounded cleanup and reply tracking.
- Extend offline regression coverage for dynamic mappings, status identity, factory operations, provisioning, lamp-group validation, protocol helpers and reply timing.

## [1.6.0] - 2026-12-16

- Expose the original AwoX Home Control friendly names for all 48 registered models through `AwoXModel.friendly_name`.

## [1.5.0] - 2026-12-14

- Add pure `matches()` comparisons for schedule, presence, power-cut and PIR settings.
- Compare active timer durations with a one-minute countdown tolerance and the firmware's low-byte normalization at multiples of 256 minutes.
- Preserve the original nine PIR readback bytes in `PirSettings.raw_settings`.

## [1.4.0] - 2026-12-13

- Read and write both time-program slots through the program API.
- Return `Result[T]` from device reads and confirmed writes, preserving decoded responses and partial results.
- Default device reply timeouts to 15 seconds per GATT write, including each part of paired routines.
- Add immutable schedule, presence and power-cut scene edits plus temperature and color conversions.
- Use `transition_ms` for immediate commands and `transition_minutes` for stored routines.
- Expose the timer's reported minutes and add never-off and weekday helpers for paired routines.
- Add `write_timer()` and `write_program()` for writes without a device ACK wait.
- Expose `hs_to_native()`, `parse_time29_ack()` and model descriptor accessors on `AwoXModel`.
- Remove `parse_lamp_status()` from the public API.

## [1.3.1] - 2026-12-05

- Report a color temperature range of 2700-6500 K for EGLO-ZM-TW lamps.

## [1.3.0] - 2026-12-05

- Rename the Python distribution to `eglo-connectz-python`. The import remains `awox`.
- Add `BleakGattTransport` for local Linux Bluetooth and ESPHome clients. The Linux path handles the mislabeled notification descriptor and allows Bleak to finish its internal connection recovery.
- Expose the negotiated ATT MTU through `get_mtu_size()` on both transports.
- Consolidate the BLE connection and notification lifecycle across ESPHome and
  BlueZ. Retain one owner through failed or delayed cleanup and invalidate lost
  links before dispatching application callbacks.
- Avoid repeated cancellation of pending GATT and native BlueZ tasks; preserve
  the ESPHome registration lock across backend registry replacement. Preserve
  caller cancellation during BlueZ route, MTU and HCI operations, and release
  both HCI callbacks when notifications stop.
- Reject stale direct GATT results and clean up late standalone proxy startup
  failures without affecting a new proxy context.
- Validate the selected ESPHome backend before native Connect and skip local HA
  candidates before they reserve a slot.
- Update status caches before dispatching callbacks. Expire reply windows before
  checking for overlap and invalidate pending receipts on logical link loss.

## [1.2.0] - 2026-11-29

- Add `disconnect(wait_for_cleanup=True)` to wait for pending session cleanup.

## [1.1.0] - 2026-11-27

- Expose `AwoXModel.color_temperature_range_kelvin` for models with adjustable white.
- Accept 2200 K in Kelvin setters and encode it as 454 mired.
- Rename the project to EGLO connect.z Python.

## [1.0.0] - 2026-11-27

- Expose `is_valid_unicast_mesh_id()` for validating individual device addresses.
- Allow an existing mesh session to reconnect after ESPHome proxy loss once the
  prior BLE connection is confirmed closed locally.
- Check that Pair, Command and Notify are present in the same GATT service
  before starting the mesh login.
- Read supported main lamp `da.b` and `da.c` lamp status frames and
  apply the registered lamp model check to `da.d` as well.
- Expose Dual Zone controls and the fixed RGBW white-picker setting as model
  metadata.
- Read cached Dual Zone status with `get_status(zone=...)` on a lamp or
  `get_status(mesh_id, zone=...)` on a session. Both zones are reported by `on_status`.
- Expose the control zone as `LampStatus.zone` (0 or 1 for Dual Zone,
  `None` for ordinary lamps) and the received zone byte as `MeshStatusFrame.zone_raw`.
  As in the APK, valid Dual Zone reports map raw value 1 to zone 0 and other
  raw values to zone 1.
- Restrict public Dual-Zone setters to integer zones 0 and 1.
- Rename the brightness, Kelvin and raw hue/saturation methods to state their
  input units, and rename the PIR reading to `read_pir_luminosity_raw()`.
  Add `set_hs()` and `set_dual_zone_hs()` for degrees and percent.
  Both accept hue through 360°, which encodes as raw hue 254.

### Upgrading from 0.1.0

- Use the explicit brightness, Kelvin and HS setter names documented in the
  command reference, and use `read_pir_luminosity_raw()` for PIR readings.
- Use `LampStatus.hs_raw` for the hue/saturation pair, `LampStatus.zone`
  for the logical zone and `MeshStatusFrame.zone_raw` for the wire value.
- For a known Dual Zone lamp, `on_status` now reports both zones. Use
  `status.zone` when routing updates to separate light controls.

## [0.1.0] - 2026-11-25

- AwoX Home Control Bluetooth frame encoders, decoders and mesh login support.
- ESPHome Bluetooth proxy discovery, transport and advertisement monitoring.
- Power, color, brightness, transitions, effects, scenes, groups and Dual-Zone.
- Status, power-cut, PIR, Quiet Mode, schedules and presence operations.
- Provisioning, factory credentials and mesh removal.
- Typed API (`py.typed`), 29 standalone examples and offline regression tests.
- Documentation for installation, public commands, protocol data and safety.

Hardware behavior varies by supported model.
Check model-specific features on the intended hardware.
