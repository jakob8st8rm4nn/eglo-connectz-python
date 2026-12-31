# Provisioning

## Overview

Provisioning configures a device with mesh credentials and network parameters.
It can also initialize lamp memberships or controller and sensor destinations.
The setup requires a Bluetooth connection and successful mesh login directly to the
device being configured, not to another mesh node acting as a gateway. A successful mesh login is
not cryptographic proof of peer identity; see [Login and ATT transform](PROTOCOL_FORMAT.md#login-and-att-transform).

- [Device discovery and credentials](#device-discovery-and-credentials)
- [Direct address-zero sessions](#direct-address-zero-sessions)
- [Provisioning settings](#provisioning-settings)
- [Provisioning a device](#provisioning-a-device)
- [Initial group configuration](#initial-group-configuration)
- [Response handling](#response-handling)
- [Explicit provisioning steps](#explicit-provisioning-steps)
- [Mesh removal](#mesh-removal)
- [Protocol reference](#protocol-reference)

## Device discovery and credentials

The caller selects the device by its Bluetooth identity and supplies its
current login credentials and setup metadata. The advertisement record exposes
the available mesh name (`local_name`), `model_lookup_code`, `firmware`,
`mesh_address_unsigned` and `provisioning_byte`. Short advertisements can omit
setup fields. A missing address is not address zero, and an advertised mesh
name does not authenticate a device.

The current individual mesh address and provisioning byte are separate fields.
Address zero is a setup address, not a regular unicast address. The raw
provisioning byte can describe a setup state:

| Value | Meaning for setup |
| --- | --- |
| `0x20` | Factory or incomplete setup; does not identify which credentials are active |
| `0x60` | Standard configured state; not independent verification of all persisted network parameters |
| `0xA0` | Special provisioning branch; the library omits the standard network parameter and key writes |
| `0xE0`, other values or absent | No separate setup behavior or completion guarantee defined by the library |

The advertisement decoder preserves these values. The provisioning method does
not discover a device, select an enrollment path or infer credentials from them.
See the [Advertisement API](ADVERTISEMENT_API.md).

### Current and destination credentials

The session logs in using the credentials currently accepted by the device.
`ProvisioningSettings.credentials` contains the destination credentials.
These are independent inputs and may be identical during reprovisioning.

For a factory login:

```python
from awox import factory_credentials

current = factory_credentials(
    mac, record.model_lookup_code, record.firmware, name=record.local_name
)
```

Supply a six-byte colon-separated MAC, a registered two-byte model lookup
code and the complete advertised `firmware` value (three decimal components,
each fitting in one byte). The mesh name defaults to `unpaired`; supply the
actual current factory name for devices with a different name. The example
assumes that all required fields are present.

`factory_credentials()` selects either the default byte password `b"1234"`
or a binary 16-byte password, according to the supplied model and metadata.
The derived password is the first 16 bytes of SHA-256 over the six MAC bytes,
the fixed sequence `56 E8 50 ED CF DD 8B 99` and two zero bytes. The helper
contains the selection rules; use it rather than duplicating those rules in
the application. It returns `Credentials` and performs no Bluetooth I/O.

For a device already accepting known mesh credentials:

```python
from awox import Credentials

current = Credentials(current_name, current_password)
```

Credential fields accept strings (UTF-8) or bytes, each fitting in 16 bytes.
Binary passwords must not be re-encoded as strings. Address zero and state
`0x20` can remain after a persistent credential update; they do not prove
that a factory password is still accepted.

An explicit login rejection (Pair response `0x0E`) raises
`CredentialsRejected`, a `ValueError` subclass. Transport failures and
malformed login responses are separate errors. The library does not
automatically try alternative credentials.

## Direct address-zero sessions

To use ordinary lamp status and lighting operations at address zero, create a
direct session with `direct_factory=True` and exactly one registered device:
`{0: mac}`. This option scopes the address, not the credentials; it also
works with current mesh credentials for an incompletely configured lamp.

```python
from awox import AwoXMeshSession

async with AwoXMeshSession(
    transport_factory, current, {0: mac},
    device_models={0: model_name}, direct_factory=True,
) as mesh:
    lamp = mesh.lamp(0)
    status = await lamp.read_status()
    # Optional manual identification using ordinary lamp commands:
    # await lamp.set_power(True)
    # await lamp.set_power(False)
```

The transport factory must connect directly to the selected device.
`request_status()` sends a status query without a reply wait;
`read_status()` waits for a new identity-matched lamp status. The direct
session uses the existing status decoders and identity checks (full MAC or the
transmitted MAC suffix). Supply the selected lamp's registered model name
in `device_models` (for example, `"EGLO-ZM-RGB-TW"`) when it reports the
full-MAC `da.b` layout, which carries no model code. See [Status
queries](PYTHON_API.md#status-queries). The direct session also supports the
ordinary lamp membership methods, with the [factory ACK
exception](#factory-group-acknowledgement) for an acknowledged write at
address zero.

Ordinary registered lamp targets and the default low-level status encoder do
not accept address zero. Raw addressed frame builders and the explicit
provisioning operations retain their protocol-level address handling.
`provision(0, ...)` itself does not require the `direct_factory` option.

The library does not provide an automatic identification effect, restore a
previous light state or add a device to an application registry. For an
already configured lamp use its ordinarily registered individual address and
the mesh credentials it currently accepts.

## Provisioning settings

```python
from awox import Credentials, ProvisioningSettings

settings = ProvisioningSettings(
    credentials=Credentials(target_name, target_password),
    network_key=target_network_key,
    channel=20,
    group_address=0,
)
```

| Field | Meaning |
| --- | --- |
| `credentials` | Destination mesh name and password |
| `network_key` | Destination key, exactly 16 bytes |
| `channel` | Unsigned byte, default 20 |
| `group_address` | First network group field, unsigned 16-bit integer, default 0 |

Use the existing network key when adding a device to an existing mesh.
The library does not generate or retrieve mesh credentials or keys. Encoding
a channel or group value does not establish that a device supports it.

Let the destination name be UTF-8 encoded (or supplied as bytes), then
zero-padded to 16 bytes. `settings.network_frame()` uses:

- The first two bytes as the network ID.
- The first six bytes in reverse order followed by `C1 A4` as the extended
  network ID.
- The supplied first group address and zero for the second network group
  field (`reserved` in the low-level builder).

These network identifiers are distinct from the individual device address.
See [Protocol reference](#protocol-reference) for the frame layout.

## Provisioning a device

```python
from awox import AwoXMeshSession

async with AwoXMeshSession(transport_factory, current) as mesh:
    result = await mesh.provision(
        current_id,
        settings,
        groups=initial_groups,
        provisioning_byte=record.provisioning_byte,
        disconnect_timeout=10,  # Optional independent cleanup wait limit.
    )

print(result.completed, result.mesh_id)
```

| Argument | Meaning |
| --- | --- |
| `mesh_id` (here `current_id`) | Current individual device address, including factory address zero |
| `settings` | Destination `ProvisioningSettings` |
| `groups` | Optional ordered group list, default `None` |
| `timeout` | Final completion reply timeout in seconds, default 20.0; positive, finite and at most 60 |
| `provisioning_byte` | Current raw provisioning byte (integer 0–255) or `None` |
| `disconnect_timeout` | Optional independent cleanup wait limit in seconds, positive and finite; default `None` preserves ordinary disconnect behavior |

The method validates inputs before starting writes. The standard sequence is:

1. Send the optional `0x0C` group list if `groups` is not `None`.
2. Write the destination name and password (Pair04 and Pair05), each padded
   to 16 bytes and encrypted with the current session key.
3. Read the pairing characteristic and require a Pair07 response.
4. Send network parameters (`0x03`).
5. Send the network key (`0x04`), wait for the completion notification
   (`0x83`) and decode its address.
6. Release the direct session and initiate connection cleanup.

The optional group write has no positive-ACK gate. A missing or invalid
Pair07 response raises an error and stops the sequence. There is no additional
setup pause. With `provisioning_byte=0xA0`, steps 4 and 5 are skipped after
Pair07 and the method returns `ProvisioningResult(False, None)`.
Other byte values (including `None`) use the standard sequence; the library
does not classify them as safe or applicable setup states.

The caller must use the direct session exclusively for provisioning until the
attempt ends. A provisioning lock serializes setup calls, but does not make
concurrent ordinary commands safe. On completion or error, the method
initiates cleanup of the connection used for the attempt if the session still
owns it, since the credentials may have changed. It does not close a
replacement connection. Cleanup errors can propagate, and pending cleanup
can continue after the call ends; physical disconnection is not guaranteed
on transport failure. Input validation errors before the attempt do not
initiate setup or close the session as a provisioning side effect.

A later call on a newly logged-in direct session starts a new sequence,
including credential writes, even when the current and destination
credentials are identical. The optional group write and the `0xA0` branch
are still determined by the arguments of that call. The library does not
resume a previous attempt or reconnect automatically.

[Example 26](../examples/app_26_remote_provisioning.py) demonstrates explicit
caller-controlled timing and ordered controller group setup; these are not
implicit operations of the session.

## Initial group configuration

The optional `groups` list and `ProvisioningSettings.group_address` are
separate protocol inputs. The following model profiles describe the intended
encoding of initial memberships or destinations, not device capability
negotiation or a guarantee of accepted settings.

| Device configuration | `groups` | `group_address` |
| --- | --- | --- |
| Lamp, no explicit membership write | `None` | 0 |
| Lamp, explicitly clear memberships | `()` | 0 |
| Lamp, specified memberships | Complete desired membership list | 0 |
| ERCU-3groups-Zm | Three ordered destination addresses | 0 |
| ERCU-Zm / ERCU-WS-Zm | `None` | Single destination address |
| EPIR-Zm | `None` | Single sensor destination address |

The library does not select or enforce these profiles by model. The general
group-list encoder is used here, not the lamp-specific validation of ordinary
lamp writes. It accepts lists or tuples of up to 125 unsigned 16-bit
addresses and preserves their order.

### Lamp memberships

`groups=None` omits the group-list write. An empty list or tuple explicitly
writes a zero-count list; it is not equivalent to omitting the operation.
When setting lamp memberships, use `validate_lamp_groups()` to check the
complete desired list (up to seven distinct native group addresses). Use an
explicit empty list and zero network group fields when requesting no
memberships.

When omitting the separate group write, the network group fields can also
establish lamp membership entries, including zero.

### Network parameter group fields

The low-level network frame has two consecutive LE16 group fields:
`group_address` and `reserved`. The latter is not necessarily ignored by the
device; both fields can supply lamp memberships. For an initially empty lamp
list without an explicit group write, the following lists can result:

| First group field | Second group field | Resulting list |
| --- | --- | --- |
| `0x0000` | `0x0000` | `[0x0000]` |
| `0x8001` | `0x0000` | `[0x8001, 0x0000]` |
| `0x0000` | `0x8001` | `[0x0000, 0x8001]` |
| `0x8001` | `0x8002` | `[0x8001, 0x8002]` |
| `0x8001` | `0x8001` | `[0x8001]` |

The list preserves field order, can retain zero and can deduplicate identical
values. This behavior applies to lamp membership configuration, not to
controller destinations. Zero is not a native lighting group.

An explicit empty group write can keep the list empty even with nonzero
network group fields. The two inputs are not necessarily additive; the
library defines no precedence for combining nonempty explicit lists and
nonzero network group fields. For explicit lamp membership configuration,
use the group-list write with zero network group fields.

### Controller and sensor destinations

The three-group remote profile uses an ordered vector, for example:

```python
initial_groups = (0x8000, 0x8002, 0x8005)
```

Use distinct native group addresses for independent destinations. Consecutive
addresses are not required. The encoder preserves order; it neither sorts
the vector nor infers physical button numbering. A normal group-read response
from a remote does not provide its button-slot mapping.

The single-group remote, wall switch and PIR profiles use the first network
group field for the intended destination and omit the group-list write.
The API encodes these fields and does not verify how the receiving model
applies them. The second network group field remains zero in the high-level
settings interface.

Provisioning a controller or sensor does not configure the memberships of
receiving lamps. Ordinary lamp group writes are separate; see
[Mesh groups](MESH_GROUP_BEHAVIOR.md). PIR settings and raw luminosity are
independent protocol operations, not part of `provision()`; see
[PIR configuration and luminosity](PIR_BEHAVIOR.md).
The separate firmware-derived [PIR target-group candidates](PIR_BEHAVIOR.md#single-target-group-firmware-derived-commands)
access the stored single destination without a provisioning sequence.
They are experimental, not invoked by provisioning or normal lamp group
operations, and are not an automatic fallback for either.

### Initial group acknowledgement

A successful provisioning completion does not independently confirm the
initial group write. If a separate acknowledgement is required, use the
general `set_mesh_groups(current_id, initial_groups)` session operation on
the direct connection before calling `provision()` with `groups=None`. This sends the
list only once. The result indicates the device's write status, not verified
lamp membership or controller slot persistence. At address zero use the
explicit factory scope described below. This list-write path applies only
when the relevant profile uses 0x0C. It is not a means to verify or change
the EPIR-Zm single destination in 0x03; for that stored field the separate
experimental direct 0x10/0x0F commands are described in [PIR target groups](PIR_BEHAVIOR.md#single-target-group-firmware-derived-commands).

## Response handling

### Completion and address

`provision()` returns a `ProvisioningResult` on normal return:

| Field | Meaning |
| --- | --- |
| `completed` | True when a standard `0x83` completion notification is observed |
| `mesh_id` | Unsigned LE16 address decoded from the first two payload bytes of that notification, or `None` if unavailable |

The standard completion layout contains the opcode, two address bytes, a
status byte and 16 trailing bytes. This is the decrypted message layout,
not the encrypted BLE envelope. The library matches `0x83` by opcode during
the reply window of the network-key write, without filtering by reply address.
The BLE decoder requires a full 16-byte encrypted block, so a decoded
notification contains at least 16 payload bytes, including the two address
bytes for `0x83`. `mesh_id=None` represents the absence of a completion
reply or is a defensive result for a payload without those bytes; it is not a
separate on-wire address value. The library does not interpret the completion
status byte or trailing bytes. Status values `0x00` and `0x01` are not
distinguished by the result type.

`0x0B` is a separate address notification. It can report an earlier address,
including zero, or a new address. The library neither waits for it nor
compares it with or substitutes it for the current `0x83` address.
A login-time address is not a provisioning result.

A completion reply captured during a successful GATT key write is retained.
If the write has completed and the link closes after capturing the reply,
the method can still return the captured completion. A failed key write or
a connection failure without completion is not converted into confirmation.

`completed=True` indicates observation of `0x83`, not independent
verification of credentials, group settings, device reachability or
persistent configuration. An address returned by the device may be invalid,
unchanged or in conflict with another device. The result preserves any
decoded 16-bit value, including zero. The library does not wait for an
updated advertisement, reconnect or issue a status query automatically.

After reprovisioning a three-group remote, advertisements can retain the
previous address while direct replies report the new one. The advertised
address can update after restart. An old advertisement alone does not establish
failure, and a direct response does not prove indirect reachability at the
requested address.

### Address validity and conflicts

Devices assign their own individual mesh address during the standard setup;
the library does not allocate it. A device can return an address in the
native group range, which is not a valid unicast device ID. Commands to
that range can be interpreted as group commands. Distinct devices can also
receive the same address.

`is_valid_unicast_mesh_id(value)` checks for an integer in
`0x0001`–`0xFFFE`, excluding `0x8000`–`0x80FF`. Address zero is
reserved for setup and does not identify a unique factory device in a mesh.
An individually valid mesh address is not necessarily unique. The Bluetooth
identity and individual mesh address are distinct identifiers.

The session validates its registered device mapping but does not maintain
a mesh-wide address registry or automatically repair assignments. Address
validity and conflict management are separate from observing completion.

### Timeouts and incomplete attempts

The `timeout` parameter bounds only the final reply window following the
GATT key write. As with other acknowledged operations, capture is armed before
the write; the deadline starts when it completes. Earlier writes, pairing
reads and connection cleanup have separate limits. It is not a deadline
for the whole setup. A positive, finite `disconnect_timeout` optionally bounds
the final cleanup wait; it does not shorten any provisioning reply window.
If it expires, the method raises TimeoutError rather than returning a result.
Pending cleanup retains ownership of the old connection, and new connections
remain blocked until cleanup succeeds. `disconnect(wait_for_cleanup=True)`
can await the pending cleanup.

`completed=False` means the standard completion notification was not
observed, including the `0xA0` branch. Transport errors and an invalid Pair07
response can raise instead of returning a result. None of these outcomes
establishes that the device retained its previous configuration.

Provisioning is not atomic. Group configuration, credentials or network
parameters can change before a later step fails. A new login can establish
which credentials are accepted, but login alone does not confirm the stored
network key or other setup parameters. Independent checks of a configured
device and its stored settings are separate operations.

The library does not automatically retry, reset, roll back, resume or verify
an incomplete setup. The caller must determine the current state before
initiating another explicit sequence.

## Explicit provisioning steps

The following operations are available on a direct session after successful mesh login.
Successful completion of an individual send does not run later steps.

| Session method | Purpose |
| --- | --- |
| `write_mesh_groups(mesh_id, addresses)` | Send a group list without device ACK wait |
| `set_mesh_credentials(name, password)` | Send Pair04 and Pair05 |
| `read_pair_response()` | Read the pairing characteristic |
| `set_network_parameters(settings)` | Send the `0x03` network parameter frame |
| `set_network_key(key)` | Send the `0x04` network key frame without device reply wait |
| `send_and_track_reply(frame, opcode, timeout=...)` | Send a frame once and track a matching device reply |

For an incomplete lamp setup with destination credentials already active,
the network parameters and key can be sent separately without repeating
the credential update:

```python
from awox.provisioning import build_network_key

await mesh.set_network_parameters(settings)
receipt = await mesh.send_and_track_reply(
    build_network_key(settings.network_key), 0x83, timeout=20.0
)
completion = await receipt.wait()
```

This example sends both network frames; sending only the key does not
establish the remaining setup parameters. The individual operations are
not a high-level recovery API and do not return a `ProvisioningResult`.
The caller owns sequencing, response interpretation and connection cleanup.
There is no automatic resume or device-independent recovery guarantee.

### Factory group acknowledgement

A directly connected device at setup address zero can acknowledge a
`0x0C` write with reply address `0xFFFF`. The convenience method
`mesh.set_mesh_groups(0, ...)` enables this exception in an explicit
`direct_factory=True` session. The standalone reply tracker can also
request it:

```python
from awox.groups import set_mesh_groups, parse_mesh_groups_set_result

receipt = await mesh.send_and_track_reply(
    set_mesh_groups(0, initial_groups),
    0x0C,
    target=0,
    factory=True,
)
reply = await receipt.wait()
if reply is not None:
    response = parse_mesh_groups_set_result(bytes((reply.opcode,)) + reply.payload)
    print(response.success, response.status_code)
```

The tracker sends the frame itself. `factory=True` is restricted to opcode
`0x0C` and target zero; it accepts either reply address zero or `0xFFFF`.
It is not a general address filter bypass and does not make `0xFFFF` a
native membership address. See [Explicit response tracking](PYTHON_API.md#explicit-response-tracking).

## Mesh removal

```python
await mesh.remove_from_mesh(mesh_id)
```

Removal sends one addressed `0x01` query to a valid individual device ID;
setup address zero is not accepted. The library does not wait for an ACK,
retry, check resulting credentials or verify the new device state. Removal
can interrupt the connection and return a device to setup addressing.
It is not a guaranteed full factory reset or proof that all former group
or controller settings were erased.

The command does not edit the memberships of other lamps or an application
or cloud registry. Any subsequent provisioning, mapping update or independent
verification is a separate operation.

## Protocol reference

The `awox.provisioning` module provides credential selection, settings,
result types and frame builders. The following layouts describe the command
data, excluding the transport frame header; the opcode is shown separately.

| Operation | Opcode or pairing command | Fields after opcode |
| --- | --- | --- |
| Initial group write | `0x0C` | Current device address LE16, count (1 byte), group addresses BE16 |
| Mesh name update | Pair04 | Encoded mesh name |
| Mesh password update | Pair05 | Encoded mesh password |
| Credential update response | Pair07 | Pairing characteristic response |
| Network parameters | `0x03` | Channel (1 byte), network ID (2 bytes), extended network ID (8 bytes), first group LE16, second group LE16, trailing zero |
| Network key | `0x04` | Network key (16 bytes), trailing zero |
| Address notification | `0x0B` | Device address LE16, separate from provisioning completion |
| Completion | `0x83` | Device address LE16, status byte, trailing bytes |
| Mesh removal | `0x01` | Individual device address LE16 |

Pair04 and Pair05 use the pairing characteristic, not an addressed query.
The credential update uses the current session key.

The network parameter and key frames contain no individual destination
address. They operate on the directly connected device. The initial group
write is addressed to its current mesh ID.

| Function or type | Purpose |
| --- | --- |
| `factory_credentials(mac, model_code, firmware, name=...)` | Select or derive factory login credentials |
| `ProvisioningSettings` | Validate and represent destination settings |
| `ProvisioningResult` | Represent observed completion and its optional raw address |
| `build_provision_network(..., group_address=0, reserved=0)` | Build network frame with both group fields |
| `build_network_key(network_key)` | Build network key frame |
| `remove_from_mesh(destination)` | Build addressed removal frame |

Use the explicit frame API if the second network group field is required.
The high-level settings object encodes that field as zero. See the
[Command reference](COMMAND_REFERENCE.md) and [Python API](PYTHON_API.md)
for public signatures and session behavior.
