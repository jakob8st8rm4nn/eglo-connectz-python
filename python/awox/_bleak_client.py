"""Shared Bleak client lifecycle and GATT operations."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Callable

from ._bluez_routing import capture_ha_backend
from .frames import COMMAND_UUID, NOTIFY_UUID, PAIR_UUID, SERVICE_UUID
from .transport import (
    ConnectionLost,
    DisconnectCallback,
    MissingCharacteristic,
    _REQUIRED_MESH_CHARACTERISTICS,
    _notification_bytes,
    _observe_task_result,
    _gatt_bytes,
)

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True, eq=False)
class _NotificationRegistration:
    client: Any
    callback: Callable[[bytes], None]
    valid: bool = True
    resource: Any = None  # The selected backend's subscription data.


@dataclass(slots=True, eq=False)
class _ConnectionOwner:
    """One physical attempt, retained until its last possible side effect ends."""

    disconnected: DisconnectCallback | None = None
    client: Any = None
    support: Any = None
    backend: Any = None
    phase: str = "opening"
    connecting: bool = False  # Native connect has not returned yet.
    close_required: bool = False  # A physical close is still owed.
    notification: _NotificationRegistration | None = None
    native_tasks: dict[asyncio.Task, bool] = field(default_factory=dict)


class _BleakClientTransport:
    """Manage a Bleak client and the GATT operations shared by both adapters."""

    def __init__(self, device, *, client_factory=None) -> None:
        self.device = device
        self._factory = client_factory
        self._bluez = None
        self._esphome = None
        self._owner: _ConnectionOwner | None = None
        # A replacement request reserves admission while the old owner closes.
        # Until that completes it owns no client, monitor or subscription.
        self._opening: _ConnectionOwner | None = None
        self._characteristics = {}
        self._cleanup_lock = asyncio.Lock()

    @property
    def _client(self):
        owner = self._owner
        if (owner is not None and owner.phase == "active"
                and getattr(owner.client, "_backend", None) is owner.backend):
            return owner.client
        return None

    @property
    def _notification(self):
        return self._owner.notification if self._owner is not None else None

    def _select_support(self, backend):
        for support in (self._bluez, self._esphome):
            if support is not None and support.supports_backend(backend):
                return support
        return None

    def _remember_backend(self, owner, backend):
        if backend is not None and backend is not owner.backend:
            owner.support = self._select_support(backend)
            owner.backend = backend

    def _invalidate_owner(self, owner: _ConnectionOwner) -> None:
        if owner.phase != "closing":
            owner.phase = "closing"
            if owner.notification is not None:
                owner.notification.valid = False
            if self._owner is owner:
                self._characteristics.clear()

    def _report_loss(self, owner: _ConnectionOwner) -> None:
        """Single, synchronous logical loss path for Bleak and HCI callbacks."""
        if self._owner is not owner or owner.phase == "closing":
            return
        self._invalidate_owner(owner)
        if self._bluez is not None:
            self._bluez.close_monitor_after_loss()
        try:
            if owner.disconnected is not None:
                owner.disconnected(0)
        except (Exception, asyncio.CancelledError):
            _LOGGER.exception("BLE disconnect callback failed")

    def _on_disconnect(self, owner, client):
        # Bleak's local backend may recover internally within one connect.
        # ESPHome loss must not be suppressed during setup.
        if owner.connecting and self._bluez is not None and self._bluez.supports_backend(getattr(client, "_backend", None)):
            return
        self._report_loss(owner)

    async def _close_owned_client(self, owner: _ConnectionOwner) -> None:
        if self._owner is not owner:
            return
        self._invalidate_owner(owner)
        async with self._cleanup_lock:
            if self._owner is not owner:
                return  # Another explicit cleanup already released it.
            # Even a failed monitor close must not prevent the owned BLE link
            # from being closed. A preparing monitor may exist on an ESP route.
            try:
                if self._bluez is not None:
                    self._bluez._close_monitor()
            finally:
                client = owner.client
                while client is not None and owner.client is client:
                    if owner.close_required:
                        # Claim this close before awaiting it. A late connect
                        # can request another close while it is in flight.
                        owner.close_required = False
                        try:
                            backend = getattr(client, "_backend", None)
                            if owner.connecting or owner.backend is None:
                                self._remember_backend(owner, backend)
                            target = client
                            if owner.backend is not None and backend is not owner.backend:
                                # A changed wrapper cannot close our original link.
                                target = backend = owner.backend
                            if owner.support is self._esphome and self._esphome is not None:
                                await self._esphome.disconnect_client(client, backend, target)
                            else:
                                await target.disconnect()
                        except BaseException:
                            owner.close_required = True
                            raise
                    if owner.support is not None:
                        await owner.support.finish_client_cleanup(owner)
                    if not owner.close_required:
                        break
                if not owner.connecting:
                    # Late callbacks may still retain the owner. Drop the
                    # released client and subscription rather than a second
                    # reference to an already completed native operation.
                    owner.client = owner.backend = owner.support = None
                    owner.notification = owner.disconnected = None
                    self._owner = None

    async def connect(self, disconnected: DisconnectCallback) -> None:
        """Connect one BLE client, with disconnect observation."""
        if self._cleanup_lock.locked():
            raise ConnectionLost("previous BLE client cleanup is still pending")
        if self._opening is not None:
            raise ConnectionLost("previous BLE connection attempt is still pending")
        if not callable(disconnected):
            raise TypeError("disconnect callback must be callable")
        if self._bluez is None and self._esphome is not None:
            self._esphome.check_configuration()
        attempt = self._opening = _ConnectionOwner(disconnected)
        try:
            if self._owner is not None:
                await self._close_owned_client(self._owner)
            if attempt.phase != "opening":
                raise ConnectionLost("BLE connection replaced during cleanup")
            self._owner = attempt
            client = await self._open_client(attempt)
            # A native attempt can return after an explicit early disconnect.
            # Never publish it, including a late connect that reopened a link.
            if attempt.phase != "opening" or self._owner is not attempt:
                await self._close_abandoned_client(attempt)
                raise ConnectionLost("BLE connection completed after close or replacement")
            if getattr(client, "_backend", None) is not attempt.backend:
                await self._close_abandoned_client(attempt)
                raise ConnectionLost("BLE backend changed before connection was published")
            if not client.is_connected:
                raise ConnectionLost("BLE connect returned without a connected client")
            if self._esphome is not None and attempt.support is None:
                try:
                    await self._close_owned_client(attempt)
                finally:
                    raise RuntimeError("non-ESPHome BLE backend refused")
            if self._bluez is not None:
                if attempt.support is self._bluez:
                    self._bluez.connection_ready()
                else:
                    try:
                        self._bluez._close_monitor()
                    except Exception:
                        await self._close_owned_client(attempt)
                        raise
            attempt.phase = "active"
        except BaseException:
            if self._owner is attempt:
                self._invalidate_owner(attempt)
                if self._bluez is not None:
                    self._bluez.close_monitor_after_loss()
                if attempt.client is None:
                    self._owner = None
            raise
        finally:
            self._opening = None

    async def _close_abandoned_client(self, owner) -> None:
        owner.close_required = True
        cleanup = asyncio.create_task(self._close_owned_client(owner))
        cleanup.add_done_callback(_observe_task_result)
        # Do not let a backend cleanup error replace the primary connect error.
        # A failed/cancelled close retains the owner for an explicit retry.
        await asyncio.wait({cleanup})

    async def _open_client(self, owner):
        """Exactly one client.connect() call, with failed-client ownership retained."""
        if self._factory is None:
            raise RuntimeError(
                "ESPHome client factory is required; use ESPHomeProxy.create_transport()"
            )
        if not getattr(self.device, "address", None):
            raise ValueError("a proxy-discovered BLEDevice with address is required")
        client = self._factory(
            self.device,
            disconnected_callback=lambda client: self._on_disconnect(owner, client),
            pair=False,
            _is_retry_client=True,
        )
        if self._bluez is not None:
            await self._bluez.check_before_connect(client)
        if owner.phase != "opening":
            raise ConnectionLost("BLE connection replaced during preflight")
        esp_only = self._esphome if self._bluez is None else None
        if self._bluez is not None:
            self._bluez.prepare_connect(client)
        elif esp_only is not None:
            backend = getattr(client, "_backend", None)
            if (not callable(getattr(client, "_async_get_best_available_backend_and_device", None))
                    and backend is not None and not esp_only.supports_backend(backend)):
                try:
                    from bleak.backends.client import BaseBleakClient
                except ImportError:
                    pass  # Custom factories can operate without Bleak installed.
                else:
                    if isinstance(backend, BaseBleakClient):
                        raise RuntimeError("non-ESPHome BLE backend refused")
        # A rejected direct candidate is not ours to disconnect. Ownership
        # begins only after the preflight succeeds. HA can still reject an
        # unselected candidate inside its deferred selection hook.
        owner.client = client
        owner.close_required = True
        self._remember_backend(owner, getattr(client, "_backend", None))
        owner.connecting = True
        try:
            try:
                with capture_ha_backend(client, owner, self._remember_backend, esp_only=esp_only):
                    if self._bluez is not None:
                        await self._bluez.connect_client(client, owner)
                    else:
                        await client.connect()
            finally:
                owner.connecting = False
                if owner.client is client:
                    self._remember_backend(owner, getattr(client, "_backend", None))
        except BaseException:
            if owner.phase == "closing" and owner.client is client:
                await self._close_abandoned_client(owner)
            raise
        return client

    async def discover_services(self) -> dict[str, frozenset[str]]:
        """Discover services on the connected BLE client."""
        client = self._client
        if client is None or not client.is_connected:
            raise ConnectionLost("transport is not connected")
        self._characteristics.clear()
        services = {}
        for service in client.services:
            chars = set()
            for characteristic in service.characteristics:
                uuid = characteristic.uuid.lower()
                chars.add(uuid)
                # Ambiguous UUIDs require a service-aware backend, not an
                # arbitrary choice of a characteristic handle.
                self._characteristics[uuid] = (
                    None if uuid in self._characteristics else characteristic
                )
            uuid = service.uuid.lower()
            # Retain an actual AwoX instance with all three session characteristics.
            # Never merge characteristics from separate instances.
            # Duplicate characteristic UUIDs remain blocked by _resolve().
            if (
                uuid != SERVICE_UUID
                or uuid not in services
                or _REQUIRED_MESH_CHARACTERISTICS.issubset(chars)
            ):
                services[uuid] = frozenset(chars)
        return services

    def _validate_mesh_targets(self) -> None:
        """Check required native targets with the same resolver as GATT I/O."""
        self._resolve(PAIR_UUID)
        self._resolve(COMMAND_UUID)
        owner = self._owner
        if owner is None:
            raise ConnectionLost("transport is not connected")
        support = owner.support
        if support is None:
            self._resolve(NOTIFY_UUID)
            return
        characteristic = support._notify_characteristic()
        if support is self._esphome:
            support._require_esphome_backend(owner.client, characteristic.handle)

    def _begin_notification(self, owner: _ConnectionOwner, callback) -> _NotificationRegistration:
        if not self._owner_is_current(owner):
            raise ConnectionLost("BLE connection changed during notification setup")
        if owner.notification is not None:
            raise RuntimeError("1911 already subscribed")
        registration = _NotificationRegistration(owner.client, callback)
        owner.notification = registration
        return registration

    def _owns_notification(self, registration: _NotificationRegistration) -> bool:
        return (
            self._notification is registration
            and registration.client is not None
            and self._client is registration.client
        )

    def _notification_is_current(self, registration: _NotificationRegistration) -> bool:
        return registration.valid and self._owns_notification(registration)

    def _notification_is_live(self, registration: _NotificationRegistration) -> bool:
        return self._notification_is_current(registration) and registration.client.is_connected

    def _forget_notification(self, registration: _NotificationRegistration) -> None:
        registration.valid = False
        owner = self._owner
        if owner is not None and owner.notification is registration:
            owner.notification = None

    def _deliver_notification(self, registration, data, logger) -> None:
        if not self._notification_is_live(registration):
            return
        packet = _notification_bytes(data)
        if packet is None:
            return
        try:
            registration.callback(packet)
        except (Exception, asyncio.CancelledError):
            logger.exception("BLE notification callback failed")

    def _resolve(self, uuid):
        client = self._client
        if client is None or not client.is_connected:
            raise ConnectionLost("transport is not connected")
        characteristic = self._characteristics.get(uuid.lower())
        if characteristic is None:
            raise MissingCharacteristic(f"characteristic missing or ambiguous: {uuid}")
        return characteristic

    def _resolve_notify_characteristic(self, *, missing: str, unsupported: type[Exception],
                                       unsupported_message: str):
        char = self._resolve(NOTIFY_UUID)
        client = self._client
        if client is None:
            raise ConnectionLost("transport is not connected")
        matches = [c for service in client.services if service.uuid.lower() == SERVICE_UUID
                   for c in service.characteristics if c.uuid.lower() == NOTIFY_UUID]
        if len(matches) != 1 or matches[0] is not char:
            raise MissingCharacteristic(missing)
        if "notify" not in char.properties:
            raise unsupported(unsupported_message)
        return char

    async def disconnect(self) -> None:
        """Close the current BLE client or start teardown of an unfinished link.

        An unfinished native connect remains owned until it settles and any
        late link has been closed. A new connect is refused in the meantime.
        """
        if self._opening is not None:
            self._invalidate_owner(self._opening)
        if self._owner is not None:
            await self._close_owned_client(self._owner)

    def _owner_is_current(self, owner) -> bool:
        return self._owner is owner and self._client is not None

    def _owner_is_live(self, owner) -> bool:
        return self._owner_is_current(owner) and owner.client.is_connected

    def _check_result_owner(self, owner) -> None:
        if not self._owner_is_live(owner):
            raise ConnectionLost("BLE connection changed during GATT operation")

    async def read(self, characteristic: str) -> bytes:
        """Read one characteristic from the connected backend."""
        resolved = self._resolve(characteristic)
        owner = self._owner
        if owner is None:
            raise ConnectionLost("transport is not connected")
        result = await owner.client.read_gatt_char(resolved)
        self._check_result_owner(owner)
        return _gatt_bytes(result)

    async def get_mtu_size(self) -> int | None:
        """Read the current ATT MTU without changing the connection."""
        owner = self._owner
        client = self._client
        if owner is None or client is None or not client.is_connected or owner.support is None:
            return None
        mtu = await owner.support.read_mtu(client)
        if (
            self._owner_is_live(owner)
            and owner.client is client
            and type(mtu) is int
            and 23 <= mtu <= 517
        ):
            return mtu
        return None

    async def start_notify(self, characteristic, callback) -> None:
        if not callable(callback):
            raise TypeError("notification callback must be callable")
        owner = self._owner
        client = self._client
        if client is None and owner is not None and owner.phase == "active":
            raise RuntimeError("connected BLE backend changed unexpectedly")
        if owner is None or client is None or owner.support is None:
            raise ConnectionLost("transport has no connected notification backend")
        await owner.support.start_notify(owner, characteristic, callback)

    async def stop_notify(self, characteristic) -> None:
        # Retain the idempotent ESPHome stop semantics after disconnect.
        owner = self._owner if self._client is not None else None
        support = owner.support if owner is not None else self._esphome
        if support is None:
            raise ConnectionLost("transport has no connected notification backend")
        await support.stop_notify(owner, characteristic)

    async def write(self, characteristic: str, data: bytes, response: bool = True) -> None:
        # Freeze the data before HCI activation checks or a wait on its lock.
        data = _gatt_bytes(data, message="GATT write data must be bytes-like")
        owner = self._owner
        if (owner is not None and self._client is not None
                and owner.support is self._bluez and self._bluez is not None):
            await self._bluez.write(owner.notification, characteristic, data, response, self._write)
        else:
            await self._write(characteristic, data, response)

    async def _write(
        self, characteristic: str, data: bytes, response: bool = True
    ) -> None:
        """Write already validated immutable data through the connected backend."""
        owner = self._owner
        if owner is None:
            raise ConnectionLost("transport is not connected")
        registration = (
            owner.notification if data == b"\x01"
            and characteristic.lower() == NOTIFY_UUID else None
        )
        if registration is None:
            resolved = self._resolve(characteristic)
        else:
            resolved = self._check_activation_target(owner, registration)
        await owner.client.write_gatt_char(resolved, data, response=response)
        self._check_result_owner(owner)
        if registration is not None:
            self._check_activation_target(owner, registration)

    def _check_activation_target(self, owner, registration):
        if not self._notification_is_live(registration):
            raise ConnectionLost("notification subscription changed during activation")
        try:
            characteristic = owner.support._notify_characteristic()
            owner.support._check_notification_target(registration, characteristic)
            return characteristic
        except Exception:
            registration.valid = False
            raise

    async def request_mtu(self, mtu: int) -> int:
        """Raise NotImplementedError. Use get_mtu_size() to read the current ATT MTU."""
        raise NotImplementedError(
            "Bleak has no portable public explicit MTU-request API; frame sizes vary by command"
        )
