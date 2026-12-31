# Architecture

## Ownership

The flat package separates pure protocol functions from communication:

1. `_numeric`, `_validation`, model tables and `crypto` provide small rules.
2. `frames` provides envelopes, UUIDs and ATT transforms. `authentication`
   provides credentials, proof generation and session-key derivation.
3. `lighting`, `groups`, `power_cut`, `clock`, `schedule`, `presence`, `pir`,
   `provisioning`, `status` and `advertisements` own their exact wire layouts.
4. `transport` owns one GATT channel, operation serialization, deadlines and
   cleanup. Each channel has its own queue by default; callers may explicitly
   pass the same `GattQueue` to several channels to serialize their operations.
   Independent `AwoXMeshSession` connections do not share a global GATT lock.
   BlueZ- and ESPHome-specific Bluetooth handling stays in the transports.
5. `MeshConnection` owns the channel and active session key. One `connect()`
   performs one login attempt and receive activation, never provisioning.
6. `AwoXMeshSession` owns observations and bounded response receipts. `Lamp`
   and `MeshTarget` are thin targets with no connection or independent cache.

The same session exposes lighting, status and direct-device setup operations.
Lamp membership writes share the pure group-list validator; generic session
operations and frame codecs remain independent of model-specific setup policy.

Both Bleak transport entry points use the same client lifecycle. The automatic
entry point delegates route preparation and local reception to BlueZ support,
and proxy notifications and teardown to ESPHome support. Each support component
finishes the resources it owns. The shared transport checks the ATT MTU and
discards results from a connection that changed during the read.

## Bluetooth receive activation

Before login, `MeshConnection` checks that Pair, Command and Notify are
present in the same AwoX GATT service instance. Missing characteristics stop
connection setup before the first Pair write.

The Android APK enables notifications on characteristic `1911` by writing
the CCCD descriptor `2902`. `ESPHomeNoCCCDTransport` subscribes through the
ESPHome API without a CCCD write. The BlueZ transport uses standard notifications
when available and passive HCI reception for the known mislabeled descriptor.
After subscribing, `MeshConnection` writes `0x01` to characteristic `1911` as part
of receive activation.

Each transport subscription has a shared identity tied to its BLE client.
Stopping it or detecting that its target changed invalidates delivery. The
selected support component retains the original registration until it can
complete cleanup. A late callback or queued stop cannot affect a replacement
subscription.

## One write

See [Protocol format](PROTOCOL_FORMAT.md) for the byte layouts and ATT transform.

The caller chooses a target or builds a pure Frame. The current connection is
captured; the connection serializes its writes, checks generation and encrypts
with its current key. GATT writes use `response=True`. A transport response confirms the GATT
write. A mesh reply or status readback is a separate observation. The library
does not replay the frame.

Feature codecs own transition fields and their wire layouts; see
[Lighting behavior](LIGHTING_BEHAVIOR.md#transitions-and-wire-layout).

## Replies and observations

`frames.decode_notification` decrypts the receive envelope without claiming
message authentication. `on_notification` receives this raw envelope (including
0x37), with its opcode and unchanged payload; no domain-level completion is
inferred from `kind`. The session maintains passive identity-checked status
caches, while `read_`/`set_` use validated family decoders for their returns.
Optional APK response classifications are available through
`session.decode_apk_notification` for reference-data inspection. The live
notification callback uses a single raw receive decoder. The optional
`on_device_identity` callback observes structurally parsed status before
identity filtering, without a second decoder. The caller owns identity
resolution and may replace the registered mapping without reopening the
connection, even from a synchronous notification callback while operations
are active. Only changed entries lose cached observations and invalidate their
lamp handles. Per-address mapping generations are snapshotted before waiting
and checked after existing session locks and at the `before_write` GATT hook. The
session distinguishes local `DeviceMappingChanged` errors from link loss;
no transport or command scheduler is added. Affected reply windows fail the
caller but keep their original wire selector reservation until expiry or
connection loss, so unchanged selectors and operations can continue.

The session arms receipts at the write boundary, reserves nonoverlapping
reply selectors and evaluates the receive timestamp against the deadline.
The public timing, cancellation and result contracts are described in
[Python API](PYTHON_API.md#explicit-response-tracking).

The application owns target selection, delays and retries. Low-level sends
never initiate follow-up operations. Reply locks serialize convenience calls
sharing a selector; a schedule lock spans a whole schedule operation on the
same destination and a provisioning lock guards direct-device setup. The
session coordinates these feature operations without duplicating their
codecs. See [routine access](ROUTINE_BEHAVIOR.md#paired-configuration-access)
and [provisioning](PROVISIONING.md#provisioning-a-device) for the sequences.
PIR settings, luminosity and experimental target-group operations each issue
one explicit request. The PIR raw scene views and advertisement candidate
are pure decoding of existing bytes. `PirWritePart.matches()` is a pure
comparison of the nine pending write bytes against the original read bytes.
Selection of a direct PIR connection, group allocation, configuration reads
before/after writes and invocation of comparison or validation workflows stay
with the application. No automatic smartphone-mode connection, write/readback
transaction, cross-session ownership policy or polling loop is introduced.
The lack of source and transaction IDs on PIR replies limits correlation;
serializing requests does not establish freshness after an earlier timeout.
See [PIR requests and replies](PIR_BEHAVIOR.md#requests-and-replies).

## Lifecycle

Only one independent `ESPHomeProxy` context can be active per process.
Several mesh sessions can share it, with separate GATT locks by default.
A queued convenience operation or a later schedule part raises
`ConnectionLost` if its original connection closes or is replaced before sending.

Only one owner may use a transport/channel. A dropped connection invalidates
old status, response windows and session-key use before technical cleanup
finishes. Technical cleanup retains
ownership until it succeeds; an abandoned backend task cannot silently become
a new live session. Explicit reconnect is possible once cleanup is confirmed.
After a proxy loss, the ESPHome transport can finish local cleanup even if
the remote disconnect raises an API connection error. The BLE client and
backend must already report disconnection before the attempt and still report
it afterward. The wrapper must have released its scanner association. For a
general API connection error, the proxy API must also report disconnection.
Explicit reconnect remains the application's decision.

During local BlueZ setup, the transport waits for Bleak's final connect result.
Bleak can report an early link loss and recover within the same call. Once that
call completes successfully, disconnect notifications are forwarded immediately.
The application decides when to reconnect after a failed setup or an established
link loss.

A custom `GattTransport` must coordinate overlapping `connect()` and
`disconnect()` calls. After `disconnect()` returns successfully, an attempt
that overlapped it must be closed or invalidated so it cannot leave a physical
BLE link open. For example, the backend can invalidate the pending attempt and
dispose of any late connection it produces. `GattChannel` rejects the stale
connect result locally and can share an in-progress disconnect, so that
disconnect must also cover a link established while it is still running.

If an ESPHome API manager finishes starting after its context was closed, the
proxy stops that manager again. A failed late stop is logged and retained for
retry. Closing a newer context stops its own manager independently. To retry a
retained stop, explicitly call `await proxy.__aexit__()` on the same instance
after the newer context has closed. This cleanup wait is bounded to 15 seconds.
