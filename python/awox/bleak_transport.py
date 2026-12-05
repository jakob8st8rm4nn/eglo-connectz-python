"""Public Bleak transport for Linux Bluetooth and ESPHome clients."""

from ._bleak_client import _BleakClientTransport
from .bluez_transport import _BlueZSupport
from .esphome_transport import _ESPHomeSupport


class BleakGattTransport(_BleakClientTransport):
    """Connect through Bleak and delegate local adapter details to BlueZ support.

    Home Assistant may select its route during connect. Notification and MTU
    dispatch therefore use the backend of the connected client.
    """

    def __init__(
        self,
        device,
        *,
        client_factory=None,
        esphome_backend_type=None,
        subscribe_timeout: float = 12.0,
    ) -> None:
        if client_factory is None:
            from bleak import BleakClient

            def default_client_factory(device, *, disconnected_callback, pair, _is_retry_client):
                return BleakClient(device, disconnected_callback=disconnected_callback, pair=pair)

            client_factory = default_client_factory

        super().__init__(device, client_factory=client_factory)
        self._esphome = _ESPHomeSupport(
            self,
            backend_type=esphome_backend_type,
            subscribe_timeout=subscribe_timeout,
        )
        self._bluez = _BlueZSupport(self)
