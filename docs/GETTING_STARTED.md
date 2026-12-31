# Getting started

## Install

Use Python 3.13 for the tested ESPHome setup. From the repository root, run
`python -m pip install ".[esphome]"`. To use the offline codecs alone, run
`python -m pip install .` on Python 3.10 or later.

For a local Linux Bluetooth adapter, install with
`python -m pip install ".[bluez]"`.

## Identify the devices

You need the mesh name and password, plus the Bluetooth MAC and mesh ID of each
lamp you want to address. For ESPHome, also prepare the proxy host and its API
encryption key if enabled. [Example 01](../examples/app_01_cloud_account_read.py)
can read available AwoX Home Control account records separately from the library.
Keep its output private because some fields identify accounts and devices.

[Example 02](../examples/app_02_bluetooth_discovery.py) discovers devices and
[Example 03](../examples/app_03_advertisement_monitor.py) observes their
advertisements. An advertisement may be short or omit the mesh ID.
`mesh_address_unsigned` gives the 16-bit address when present. Use
`awox.is_valid_unicast_mesh_id()` to check it before registering an individual
device. For a live device report, use a status query after connecting.

## Connect and read a lamp

For ESPHome, run [Example 06](../examples/app_06_read_status.py) with your settings. An
`AwoXMeshSession` takes a transport factory for the Bluetooth gateway you
choose and a mapping of target mesh IDs to Bluetooth MACs. The mapping lets
the session associate status replies with known devices. Provide the APK
model name in `device_models` when the lamp reports the full-MAC `da.b`
layout, which carries no model code.

The gateway can be the lamp itself or a reachable device in the same mesh.
Use a direct connection when reading group membership for a backup or as a
basis for a write. For more than one target on a single gateway, see
[Example 14](../examples/app_14_multiple_lamps.py).

The async context logs in, enables reception and releases the connection on
exit. If setup fails, the error reaches the caller. For setting values and
handling responses, see the [Python API](PYTHON_API.md).

For a direct connection over the local Linux adapter, the same status query uses
a different transport factory.

```python
from bleak import BleakScanner

from awox import AwoXMeshSession, BleakGattTransport, Credentials

async def read_local_status(mac, mesh_id, mesh_name, mesh_password, model_name=None):
    device = await BleakScanner.find_device_by_address(mac, timeout=10)
    if device is None:
        raise RuntimeError("Lamp not found by the local Bluetooth adapter")
    credentials = Credentials(mesh_name, mesh_password)
    models = {mesh_id: model_name} if model_name is not None else None
    async with AwoXMeshSession(
        lambda: BleakGattTransport(device), credentials, {mesh_id: mac},
        device_models=models,
    ) as mesh:
        result = await mesh.lamp(mesh_id).read_status()
        if result.success:
            assert result.response is not None
            print(result.response.brightness_percent)
        else:
            print("No valid lamp status received", result.response)
        return result
```

Ordinary reply-waiting methods return `Result[T]` even on a reply timeout.
Use `result.success` to check the outcome and `result.response` to access the
received data. `bool(result)` also reflects success; use `response is not None`
to inspect diagnostic data even on failure. Transport failures and cancellation still propagate.

The Linux process must reach the BlueZ system D-Bus service. Lamps with the
mislabeled `1911` descriptor additionally require access to a passive HCI monitor
socket. Container permissions can allow BlueZ discovery while blocking the
monitor socket.

## Choose an example

Start with [the example index](../examples/README.md). Examples 07–12
demonstrate basic light commands. See the example index for scripts that write
stored settings, scene slots, or mesh membership. Review each script's setup
values and side effects before running it.
