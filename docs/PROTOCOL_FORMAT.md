# Protocol format and transport boundary

This document describes the AwoX extended GATT protocol implemented by
the library. It is not a description of the Bluetooth SIG Mesh access
layer. The session, transport and operation contracts are described in
[Python API](PYTHON_API.md) and [Architecture](ARCHITECTURE.md).

## GATT characteristics

All UUIDs below use the base
`00010203-0405-0607-0809-0a0b0c0dXXXX`.

| Suffix | Purpose |
| --- | --- |
| `1910` | Service |
| `1911` | Device notifications |
| `1912` | Extended command writes |
| `1914` | Login and pairing |

A GATT connection and a successful login establish the session context.
Device service availability and transport operations belong to the
transport/session layer, not the frame encoders. A device reached through
the connected peer is not necessarily the peer itself.

## Login and ATT transform

`Credentials` accepts mesh name and password as strings (UTF-8) or bytes
of at most 16 bytes each. The two values are individually zero-padded to
16 bytes and XORed into a credential block `secret`.

The `crypto.aes_att_encryption(key, block)` primitive reverses the key
and input block before AES-128 encryption, then reverses the ciphertext.
`aes_att_decryption()` performs the inverse. Both operate on 16-byte
blocks.

| Step | Layout or derivation |
| --- | --- |
| Login request | `0C client_random[8] proof[8]` |
| Proof | First eight bytes of AES-ATT with key `client_random[8] + zero[8]` and block `secret` |
| Positive pairing response | `0D peer_random[8] ...` |
| Explicit credential rejection | `0E` |
| Session key | AES-ATT with key `secret` and block `client_random[8] + peer_random[8]` |

`derive_session_key()` rejects malformed responses and raises
`CredentialsRejected` for explicit credential rejection. This derivation
does not authenticate a peer's identity or verify a cryptographic tag.
Credentials for factory login and changing network membership are separate
operations; see [Provisioning](PROVISIONING.md).

## Plaintext command frame

All extended commands have the following structure (each header field is
one byte):

| Offset | Field |
| ---: | --- |
| 0 | Frame flag |
| 1 | CRC-8 |
| 2 | Length of data, 0–255 |
| 3 onward | Data |

The CRC is computed over the length byte followed by the data. The
algorithm starts at zero and processes bits least-significant first, using
the reflected polynomial value `0x6C`. `ExtendedCommand` validates the
flag, length and CRC and stores immutable plaintext bytes. It builds no
connection or hardware operation.

### Control commands

| Flag | Data |
| --- | --- |
| 1 | `destination_BE16 01 opcode[2] payload`, for destinations `0x8000–0x80FF` |
| 0 | Same structure, for all other 16-bit destinations |

The control destination appears **big-endian** on the wire. The two-byte
command is written in its transmission order, as in `06 00` for power.
The `0x01` byte is fixed in the supported layout. The payload can occupy
at most 250 bytes (five data bytes are reserved for address, fixed byte and
command). The flag rule is a framing rule, not a complete validation of
a device's group membership or address class.

`control_frame(destination_le, command_le, payload)` and
`control(destination, command_le, payload)` retain the reversed
two-byte argument convention: command argument `00 06` becomes wire
`06 00`. In contrast, `build_control(session_key, mesh_id, opcode, payload)`
takes the opcode pair in **wire order** and returns encrypted bytes.

### Query and configuration commands

Flag 2 carries `opcode[1] payload`. `query_frame()` builds a plaintext
frame from the complete data, and `build_query()` accepts an opcode and
up to 254 payload bytes and returns the encrypted frame.

Many query-family operations use `opcode address_LE16 suffix`, including
status requests, mesh-group access, and power-cut configuration. Use
`addressed_query()` to build this common layout. Other commands have
different payloads: Quiet Mode inserts an action byte before the
address; the PIR settings write (0x11), experimental local PIR target-group
read/write (0x10/0x0F), and device clock writes have no address. Both addressed
PIR reads (0x12/0x13) have source-less replies; see [PIR](PIR_BEHAVIOR.md).
Provisioning also has its own direct-peer commands. There is no universal
address field in every flag-2 packet.

The [Command reference](COMMAND_REFERENCE.md) lists the available
operations. Feature pages describe their payloads and reply semantics.
The session infers a destination from control frames and known addressed
query layouts; opaque query contents are not interpreted as device addresses.
See [mapping updates](PYTHON_API.md#device-identities-and-mapping-updates)
for how that address is used.

## Encrypted command envelope

The frame's first byte is transmitted unchanged. Bytes 1–16
(CRC, length and initial data) are zero-padded to 16 bytes when necessary,
then transformed with the session key using AES-ATT. Any data past byte 16
remains unencrypted. This is the protocol's defined layout, not an
authenticated-encryption envelope.

For a data length `n`, the wire frame length is
`1 + max(16, 2 + n)` bytes, between 17 and 258 bytes. The entire encrypted command must fit the
transport's GATT write limit; the frame encoder does not fragment it.
`seal_frame()` accepts the flag and length-prefixed body;
`ExtendedCommand.encrypt()` accepts the key for an already validated frame.
`open_frame()` checks the flag, exact declared length and CRC, returning
`DecodedFrame` with `length` and `data`. It is a command decoder, not a
notification decoder or device-authenticity check.

An offline illustration with a synthetic key and destination:

```python
from awox.frames import addressed_query, control, open_frame

key = bytes(16)
power = control(0x1234, bytes.fromhex("00 06"), bytes([1]))
assert open_frame(key, power.encrypt(key)).data.hex(" ") == "12 34 01 06 00 01"

query = addressed_query(0x1234, 0x0A)
assert open_frame(key, query.encrypt(key)).data.hex(" ") == "0a 34 12"
```

The example uses no Bluetooth connection.

## Notification envelope

Device notifications have a plaintext opcode, a 16-byte encrypted block
and any following unencrypted bytes. `decode_notification()` requires at
least 17 bytes; it decrypts the first block after the opcode and preserves
the tail. It does not interpret the payload as a CRC/length-framed
outgoing command.

The `ExtendedNotification` object contains `opcode`, `kind`, `value` and
`payload`. Opcodes `0x80` and `0x82` are classified as `mesh_status_raw`;
other opcodes are delivered as raw data for the relevant codecs. The
`authenticated` flag is false for this decoder. The protocol does not
supply an authentication tag or a universal request identifier.

An opcode-specific decoder interprets the returned fields and any available
address or status code. The session can match a response within an explicit
reply window, but that is not cryptographic device authentication or a
guarantee that a particular command caused a reply. See
[Advertisement and status decoding](ADVERTISEMENT_API.md) and
[Uniform results](PYTHON_API.md#uniform-results-for-device-requests).

## Responsibility of each layer

- Frame and feature builders validate encodable values and assemble bytes.
- The session encrypts commands, writes GATT characteristics and routes
  notifications to pending operations and status observers.
- Operation-specific acknowledgement and configuration comparisons report
  their defined protocol results, not application-level success or future
  device behavior.
- Device selection, retry policy and persistence remain the caller's
  responsibility.

See [Architecture](ARCHITECTURE.md) for the complete module boundaries.
