# EGLO connect.z Python

An unofficial Python library for discovering, controlling and provisioning
EGLO connect.z devices over Bluetooth through ESPHome proxies or a local Linux
adapter. It provides typed commands, low-level frame builders and decoders for
replies and advertisements.

The implementation is based on protocol analysis of AwoX HomeControl Android
1.14.10 and 1.14.11. Device features vary by model. The project is independent of
AwoX, EGLO and ESPHome. Legacy Telink and firmware updates are outside its scope.

## Installation

Clone this repository and run one of these commands from its root.

| Use | Command |
| --- | --- |
| Connect through an ESPHome Bluetooth proxy | `python -m pip install ".[esphome]"` |
| Connect through a local Linux adapter | `python -m pip install ".[bluez]"` |
| Work with protocol codecs offline | `python -m pip install .` |

The base package supports Python 3.10 and later. The ESPHome dependency check
runs on Python 3.13, which is the tested setup for the proxy examples.
Install the distribution as `eglo-connectz-python` and import it as `awox`.

## First connection

[Getting started](docs/GETTING_STARTED.md) shows how to query a lamp
over a local Linux adapter or an ESPHome proxy. For ESPHome, you can also run
[Example 06](examples/app_06_read_status.py).

After opening a session, a typical interaction looks like this:

```python
lamp = mesh.lamp(mesh_id)
await lamp.set_power(True)
await lamp.set_brightness_percent(50)
result = await lamp.read_status()
if result.success:
    print(result.response)
```

The first two calls send one command each. The third actively requests a
device report. A successful Bluetooth write confirms the GATT operation.
A status report describes the observed device state. Response-waiting
methods return `Result` with `success` and `response`; timeouts return a
failed result, not a bare `None`. `bool(result)` reflects `result.success`,
not whether a diagnostic response exists. To receive acknowledgements
for commands that provide them, use the methods described in the Python API.

## Documentation

- [Getting started](docs/GETTING_STARTED.md) — settings, discovery and first connection
- [Examples](examples/README.md) — 29 standalone scripts by task
- [Python API](docs/PYTHON_API.md) — sessions, commands, replies and timeouts
- [Command reference](docs/COMMAND_REFERENCE.md) — arguments and results
- [Documentation index](docs/README.md) — protocol format, lighting, PIR, routines, groups, provisioning and architecture

The library sends commands and exposes replies. Applications decide when to
send another command, how to verify an outcome and whether to retry.

## Development

Run the offline suite with `python -m pytest -q` after installing the package
and pytest. See [Offline testing](docs/TESTING.md) and
[Contributing](CONTRIBUTING.md) for details. See [Security](SECURITY.md) for
handling credentials and sharing example output.

The implementation is released under the [MIT license](LICENSE). See
[NOTICE.md](NOTICE.md) for project and reference-data information.
