# Changelog

## [1.6.0] - 2026-12-16

- Expose the original AwoX HomeControl friendly names for all 48 registered models through `AwoXModel.friendly_name`.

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

- AwoX HomeControl Bluetooth frame encoders, decoders and mesh login support.
- ESPHome Bluetooth proxy discovery, transport and advertisement monitoring.
- Power, color, brightness, transitions, effects, scenes, groups and Dual-Zone.
- Status, power-cut, PIR, Quiet Mode, schedules and presence operations.
- Provisioning, factory credentials and mesh removal.
- Typed API (`py.typed`), 29 standalone examples and offline regression tests.
- Documentation for installation, public commands, protocol data and safety.

Hardware behavior varies by supported model.
Check model-specific features on the intended hardware.
