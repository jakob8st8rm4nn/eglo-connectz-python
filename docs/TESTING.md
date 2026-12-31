# Offline testing

From the repository root:

```console
python -m pip install -e .
python -m pip install pytest
python -m pytest -q
```

No ESPHome installation, network account, proxy or physical device is needed.
pytest resolves `python` and `tests` using pyproject.toml.

The suite combines APK-related and synthetic crypto fixtures, stored
reference-byte comparisons, transport/proxy regression tests, mesh login
and session tests using a fake GATT transport, and execution of all 29 examples
with mocked external endpoints. The Bluetooth examples use the session code against simulated external
connections. The cloud example uses a simulated endpoint.

The frozen test vectors cover addresses, group lists, scene slots, immediate
light values, transitions, color conversions, dual-zone and query fields.
These comparisons establish equality with stored reference values, not
independent proof of the APK implementation. APK-derived exact-byte fixtures and model tables supply separate evidence.

Async cases cover replies during writes, expiry without waiting, optional waits,
disconnection, local cancellation, cleanup ownership, stale callbacks, login
rejection, schedule continuation and absence of hidden retransmission.
Additional cases exercise unfiltered status of unknown identities, mapping
changes inside callbacks during live operations across sessions, stale queued
commands, invalidated reply reservations and unaffected devices, direct address-zero status and
group acknowledgement, provisioning completion addresses, and validation of
lamp group writes without restricting the raw protocol codec.

PIR coverage includes lossless nine-byte settings edits and immutable scene
views, separate APK and raw field decoding, exhaustive encoded field ranges,
exact readback comparison including all 72 configuration bits, opaque scenes,
APK-decoder information loss and missing or edited readback rejection,
exact candidate 0x10/0x0F frames, complete raw configuration construction,
and one explicit request per session call (including write/readback examples,
GATT write confirmation versus a device reply, and timeout without retry).
The firmware-derived EPIR-Zm advertisement template is tested with synthetic
raw bytes at the candidate offset and nonmatching model/version/length
fixtures. These tests are not captured battery readings or proof of actual
radio replies, configuration persistence or sensor behavior.

Offline example execution is not a hardware confirmation. No automated tests
operate real cloud endpoints or Bluetooth devices. Hardware investigations and
private logs are not included in the published package.

## Optional Bluetooth dependency compatibility

The ordinary offline test job does **not** install the optional ESPHome
packages; hardware and network access are unnecessary for it. A separate CI
job installs the real ESPHome and BlueZ extras on Linux and exercises the
installed interfaces, BlueZ routing, notification cancellation and GATT cleanup.
To reproduce the job locally on Linux with Python 3.13:

```console
python -m pip install -e '.[esphome,bluez]' pytest
python -m pytest -q \
  tests/test_esphome_installed_dependencies.py \
  tests/test_bluez_transport.py \
  tests/test_bluetooth_execution_review.py \
  tests/test_bluetooth_lifecycle_consolidated.py \
  tests/test_esphome_no_cccd_transport.py \
  tests/test_bounded_gatt_cleanup.py \
  tests/test_proxy_api_start_cancellation.py
python -m pip show bleak-esphome habluetooth bleak
```

CI saves the exact resolved dependency versions in its
`esphome-resolved-versions-py313` artifact; consult the successful workflow
run for the versions tested by CI. For a local run, record the versions shown
by `pip show`. The checks cover imports and selected interfaces. The private
No-CCCD subscription still needs a real proxy and device to verify delivery.
