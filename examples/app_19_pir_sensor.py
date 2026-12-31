"""Read PIR settings and ambient level, optionally write and compare a readback.

Connect directly to the intended PIR in its manually enabled smartphone mode,
not through a lamp gateway. Enable that mode on the device before running.
The addressless settings write may change persistent settings. The example
is read-only by default. The application chooses which commands to send and when to send
them. The library never automatically reads back a write.
"""

import asyncio
from awox import (
    AwoXMeshSession, ESPHomeProxy, Credentials, PirWritePart,
    pir_timeout_seconds, pir_timeout_raw, epir_zm_illuminance_zcl,
)

# Edit the settings in your local copy; keep credentials private.
PROXY_HOST = ""
PROXY_KEY = ""
MESH_NAME = ""
MESH_PASSWORD = ""
PIR_MAC = ""                # Direct PIR device MAC, not a lamp gateway MAC
MESH_ID = 0

APPLY_CHANGES = False
READ_TARGET_GROUP = False   # 0x10 firmware candidate, not hardware validated


async def main():
    if not PROXY_HOST or not MESH_NAME or not PIR_MAC or not MESH_ID:
        raise ValueError("Set PROXY_HOST, MESH_NAME, PIR_MAC and MESH_ID in this example.")
    credentials = Credentials(MESH_NAME, MESH_PASSWORD)

    async with ESPHomeProxy(PROXY_HOST, PROXY_KEY) as proxy:
        async with AwoXMeshSession(
            lambda: proxy.create_transport(PIR_MAC),
            credentials,
            {MESH_ID: PIR_MAC},
        ) as mesh:
            settings = await mesh.read_pir_settings(MESH_ID)
            if not settings.success:
                print("PIR settings: no matching reply; nothing was written.")
                return
            assert settings.response is not None
            value = settings.response
            print("PIR settings:", value)
            print("Original settings bytes:", value.raw_settings)
            print("Nightlight wire scene:", value.nightlight_wire)
            print("Motion wire scene:", value.motion_wire)
            print("Nominal duration in seconds:", pir_timeout_seconds(value.timeout))

            luminosity = await mesh.read_pir_luminosity_raw(MESH_ID)
            if luminosity.success and luminosity.response is not None:
                print("Last available ambient raw level:", luminosity.response)
                print("EPIR-Zm firmware-derived ZCL value:", epir_zm_illuminance_zcl(luminosity.response))

            if READ_TARGET_GROUP:
                target = await mesh.read_pir_target_group()
                if target.success:
                    print("Firmware candidate target group (raw):", target.response)
                else:
                    print("Target group could not be read.")

            if APPLY_CHANGES:
                part = PirWritePart.from_read(value).with_changes(timeout=pir_timeout_raw(120))
                await mesh.set_pir_settings(part)
                print("One addressless settings write sent (no tracked device ACK).")
                # Explicit application-owned readback; matches() itself does no I/O.
                readback = await mesh.read_pir_settings(MESH_ID)
                if readback.success and part.matches(readback.response):
                    print("All nine configuration bytes match; persistence is not verified.")
                else:
                    print("PIR configuration could not be confirmed.")


if __name__ == "__main__":
    asyncio.run(main())
