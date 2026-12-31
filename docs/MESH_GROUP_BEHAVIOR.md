# Mesh groups

## Overview

Mesh groups address multiple lamps with one lighting command. Each lamp stores
its own membership list. A group does not define a communication path or
require a dedicated Bluetooth connection. The connected mesh node need not
belong to the addressed group.

- [Group addresses and memberships](#group-addresses-and-memberships)
- [Reading memberships](#reading-memberships)
- [Writing memberships](#writing-memberships)
- [Direct and indirect communication](#direct-and-indirect-communication)
- [Response handling](#response-handling)
- [Group control](#group-control)
- [Protocol reference](#protocol-reference)

## Group addresses and memberships

| Address | Purpose |
| --- | --- |
| `0x8000`–`0x80FF` | Native group addresses (256 addresses) |
| `0x0000` | Factory/setup address or local destination for supported direct operations; not an ordinary group |
| `0xFFFF` | Broadcast; not an ordinary group |

Native group addresses are scoped to a mesh. Ordinary lighting groups and
controller destinations use the same address range. Group membership belongs
to each receiving lamp, not to the connected gateway.

The lamp-specific write API accepts up to seven distinct native group
addresses. The corresponding native lamp reply serializer emits at most
seven entries. A lamp may belong to none, one or several groups, and
memberships can persist across power interruptions. This limit describes the
supported lamp membership interface, not the internal storage capacity of
all devices.

An empty membership list requests removal of all memberships of the addressed
lamp, without removing the lamp from the mesh or changing other lamps' lists. Group names,
icons and other group definitions are application metadata. The library does
not allocate group addresses, maintain a group registry or synchronize groups
with a cloud service.

### Controller destinations

Controller provisioning supports group destination configuration, including
a single destination address for the EPIR-Zm. The actual use of this
destination for sensor-triggered lighting commands is not verified by
provisioning completion. Static EPIR-Zm firmware analysis identifies the
same single stored destination in the native light-output path; actual
radio behavior and persistence remain to be verified.

Controller destinations are distinct from lamp membership lists. Assigning
a lamp to a controller's destination determines which group commands the
lamp can receive; it does not change the controller's configured destination.
For the examined EPIR-Zm firmware there are separate local single-destination
read/write handlers (0x10/0x0F), retained as
[experimental PIR target-group commands](PIR_BEHAVIOR.md#single-target-group-firmware-derived-commands).
They are not aliases for 0x08/0x0C lamp membership or a replacement for
provisioning. Their exact BLE request/response behavior is not confirmed.

A positive group-write acknowledgement from a controller does not establish
that its button destinations changed. A controller's group-read reply is not
a button-slot readback. Neither an empty reply nor numerical address order
reveals the physical button mapping. See [Initial group
configuration](PROVISIONING.md#initial-group-configuration) for the provisioning
fields used to configure controller destinations.

## Reading memberships

Use a connected session and an individually registered lamp target:

```python
lamp = mesh.lamp(mesh_id)
result = await lamp.read_mesh_groups()

if result.response is not None:
    print(result.response.status_code, result.response.group_addresses)
    print(result.success, result.response_time)
```

The method sends one `0x08` query and returns `Result[MeshGroupMembership]`.

| Response field | Meaning |
| --- | --- |
| `mesh_id` | Address from the decoded reply |
| `status_code` | Device-reported status byte |
| `group_addresses` | Tuple of returned 16-bit group addresses, in received order |
| `raw_response` | Complete decrypted response, including the opcode and trailing bytes |
| `success` | True when the device status is `0x00` |

`result.success` reflects the decoded response's `success` property.
A nonzero status returns an unsuccessful result with the original decoded
response. `result.response is None` means no decoded matching reply was
returned, not that the lamp has no memberships.

The decoder checks the opcode, header and length of the declared list. It
preserves the received values, including zero, duplicates and addresses outside
the native group range. It does not impose the seven-entry lamp write limit or
normalize the received order.

### Empty lists

An empty tuple with status `0x00` can represent a lamp with no memberships.
An indirect read can also return an empty list with status `0x00` after
internal mesh communication fails. The reply contains no separate validity flag
that distinguishes these cases. Nonzero status and missing replies do not
establish an empty membership list either.

Delayed failure-generated replies can have different timing from ordinary
successful reads. The library exposes response timing without interpreting
that timing as data validity. See [Response handling](#response-handling).
Use a direct connection when reading memberships for a backup or as the basis
for a subsequent write.

## Writing memberships

A group write replaces the complete list; it does not append entries or remove
only the supplied addresses. Include all memberships that must be retained,
including controller destinations.

```python
# Replace the entire membership list.
result = await lamp.set_mesh_groups((0x8000, 0x8001))

# To remove all memberships, explicitly send an empty list.
# result = await lamp.set_mesh_groups(())
```

| Lamp method | Behavior |
| --- | --- |
| `set_mesh_groups(addresses, timeout=15.0)` | Send once and wait for an addressed `0x0C` acknowledgement |
| `write_mesh_groups(addresses)` | Send once; return after the GATT write without waiting for a device acknowledgement |

### Validation

Both lamp methods validate the complete desired list before sending anything:
zero to seven distinct integers from `0x8000` through `0x80FF`. An empty list
is valid. Boolean values are not group addresses.

The same validation is available without a session:

```python
from awox import MAX_LAMP_GROUPS, is_valid_group_address, validate_lamp_groups

desired = validate_lamp_groups([0x8000, 0x8001])
result = await lamp.set_mesh_groups(desired)
```

`MAX_LAMP_GROUPS` is 7. `is_valid_group_address(value)` returns a boolean.
`validate_lamp_groups(addresses)` returns an immutable tuple, preserving order;
it raises `TypeError` for an input other than a list or tuple and `ValueError`
for invalid entries, duplicates or too many entries. Calling it separately is
optional when using a lamp write method.

The general session operations `write_mesh_groups(destination, addresses)`
and `set_mesh_groups(destination, addresses, timeout=...)`, as well as the raw
group-list encoder, retain the protocol-level input range: lists or tuples of
up to 125 unsigned 16-bit integer addresses. This limit follows the one-byte
query frame length (four header bytes plus two bytes per address). These
operations do not enforce native membership addresses, uniqueness or the
seven-entry lamp limit. The wider encoding range is not a statement of device
capacity or support.

### Write acknowledgement

`set_mesh_groups()` returns `Result[MeshGroupSetResponse]`. The response
exposes `mesh_id`, `status_code`, `raw_response` and `success`; the latter is
true only for status `0x00`.

A positive acknowledgement reports the device's successful write status. It
does not contain the resulting list or independently verify persistence.
A negative or missing acknowledgement does not establish that the previous
list remains unchanged. A negative acknowledgement can occur even when the
desired list has been stored.

Membership replacement is not an atomic transaction. In the indirect
replacement path, existing memberships can be cleared before new entries are
added individually. A failed operation can therefore leave a partial list.
The library does not automatically retry, read back or roll back the write.
Use a separate read when the resulting list is required.

## Direct and indirect communication

A direct operation uses a Bluetooth connection to the target device. An
indirect operation uses a connected node as a gateway to another device in
the same mesh. Both use the same group-list commands. A lamp can process a
raw group-read query addressed to zero or its own address locally; a broadcast
address does not request the membership lists of all lamps.

`mesh.lamp(mesh_id)` selects a registered individual destination; it does not
open another Bluetooth connection. No preceding light-status or routine
request is required by the group API. Membership operations are available on
a session with successful mesh login.

Indirect operations involve additional device-side exchanges. A connected
gateway does not guarantee that the target can be reached, and the reply can
be generated by the gateway rather than the target. An address field in a
group reply is not independently authenticated device provenance.

A directly connected three-group remote can return its own address and a
nonzero status in response to a read addressed to another destination.
The session still requires the expected reply address. Such a response does
not verify the addressed device's memberships, the remote's button destinations
or its indirect mesh reachability.

## Response handling

### Reply window and timing

Both acknowledged group methods use the standard positive, finite reply
timeout (default 15 seconds). See [response timing](PYTHON_API.md#uniform-results-for-device-requests)
for `Result.response_time` and [reply windows](PYTHON_API.md#explicit-response-tracking)
for timing and selector reservation.

A timeout bounds the reply wait for one call. It does not define a data
acceptance rule or a device-side processing deadline. In particular, indirect
reads can produce delayed invalid empty responses, and indirect writes can
require several internal exchanges, including repetitions, before an
acknowledgement is emitted. The library does not use a latency threshold to
change `result.success` or to shorten the reply window.

### Response status

| Result | Meaning |
| --- | --- |
| `success=True`, decoded response | Device status `0x00`; subject to the read/write limitations above |
| `success=False`, decoded response | Nonzero device status; original response retained |
| `success=False`, `response=None` | No valid matching reply returned within the window |

A malformed matching reply is rejected without consuming the window; a later
well-formed reply can still complete the request. The standalone decoders raise
on malformed input. Validation, transport, connection and mapping exceptions
propagate rather than being converted to a negative device status.

The protocol uses one-byte status codes. The following nonzero codes can occur
in these group operation contexts; they are not a general error code mapping
for other commands or an exhaustive diagnosis.

| Status | Group operation context |
| --- | --- |
| `0x89` | Can occur when the membership capacity is exceeded |
| `0xB8` | Duplicate entry; partial list may remain |
| `0x94` | Indirect communication failure; not proof that no change occurred |
| `0xC0` | Busy rejection |
| `0x87` | Rejected broadcast-address group read |
| `0x82` | Negative group-read status on a three-group remote; not a slot list |

The last entry refers to the status byte of a `0x08` reply, not the separate
`0x82` status notification opcode. The library treats all nonzero group
statuses as unsuccessful and preserves their raw values.

### Concurrent operations and address changes

The convenience methods serialize requests sharing the same reply selector.
Different opcodes or target addresses can have concurrent reply windows.
Overlapping explicit reply trackers are rejected while their selectors are
reserved. This is not a lock covering the entire device-side group-processing
context; concurrent group operations through one gateway can interfere with
each other or receive a busy response.

Group replies contain an opcode and an address, but no transaction ID.
A write acknowledgement also omits the requested list. A delayed reply can
match a later request with the same selector, even when requests are sequential.
The library cannot infer which write produced such an acknowledgement.

Affected group requests are subject to the same mapping invalidation and
selector reservation rules described in [Device identities and mapping
updates](PYTHON_API.md#device-identities-and-mapping-updates).

## Group control

```python
group = mesh.group(0x8000)
await group.set_power(True)
await group.set_brightness_percent(50)
await group.set_rgb(0, 0, 255)
```

`mesh.group(address)` returns a `MeshTarget`. It does not create memberships
or allocate an address. The target exposes the same immediate lighting writes
as a lamp, including power, brightness, color temperature, color, effects and
native scene save/recall. Feature support depends on the receiving device.

The control encoder sets the native group flag for `0x80xx` addresses. The
generic `group()` API accepts destinations `0x0001`–`0xFFFE`; use
`is_valid_group_address()` for native group address validation and
`mesh.broadcast()` for the explicit `0xFFFF` destination.

The library sends one addressed command, not one command per member. GATT
write completion does not confirm that all members received or applied the
command. The library does not aggregate group status or provide a group
membership inventory.

## Protocol reference

The `awox.groups` module provides frame builders and response decoders
without Bluetooth I/O.

| Operation | Opcode | Query or decrypted reply data (including opcode) |
| --- | --- | --- |
| Read request | `0x08` | Opcode, device address LE16, three zero bytes |
| Read reply | `0x08` | Opcode, device address LE16, status, count, group addresses LE16 |
| Write request | `0x0C` | Opcode, device address LE16, count, group addresses BE16 |
| Write reply | `0x0C` | Opcode, device address LE16, status |

Count and status each occupy one byte. A native seven-entry read list occupies
19 meaningful decoded bytes including the header; the reply can include padding. The decoder uses the declared count,
ignores trailing bytes when extracting addresses and retains the complete reply.

| Function | Purpose |
| --- | --- |
| `groups.get_mesh_groups(destination)` | Build a read request |
| `groups.set_mesh_groups(destination, group_addresses)` | Build a full-list write request |
| `groups.parse_mesh_groups_get(response)` | Decode a membership reply |
| `groups.parse_mesh_groups_set_result(response)` | Decode a write acknowledgement |

The general session method `read_mesh_groups(destination, timeout=...)` adds
response tracking to the read codec. For the direct address-zero scope and
special `0xFFFF` write acknowledgement, see
[Provisioning](PROVISIONING.md#factory-group-acknowledgement).
See also the [Command reference](COMMAND_REFERENCE.md) for all public
signatures.
