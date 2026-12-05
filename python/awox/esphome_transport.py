"""Opt-in ESPHome-specific Bleak transport for 1911 without a CCCD.

The ESPHome backend private API is intentionally isolated here. Fail closed
if its ABI changes or if the actual selected backend isn't ESPHome. This is
not a portable Bleak notification implementation.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Callable
from dataclasses import dataclass

from ._bleak_client import _BleakClientTransport
from ._validation import _valid_timeout
from .frames import NOTIFY_UUID
from .transport import (
    CCCD_UUID,
    ConnectionLost,
    _notification_bytes,
    _observe_task_result,
    _result_before_deadline,
    _task_failed,
    _wait_for_tasks_until,
)


_LOGGER = logging.getLogger(__name__)


def _notify_cleanup(value):
    if (
        not isinstance(value, (tuple, list))
        or len(value) != 2
        or not all(callable(item) for item in value)
    ):
        raise RuntimeError(
            "ESPHome backend subscription result must contain two cleanup callables"
        )
    return tuple(value)


@dataclass(slots=True)
class _ESPHomeRegistration:
    handle: int
    registry: dict
    # Native start Task until publication, then the validated cleanup tuple.
    subscription: asyncio.Task | tuple | None = None
    cleanup_uncertain: bool = False


class _ESPHomeSupport:
    """CCCD-free notifications and proxy-specific client teardown."""

    def __init__(self, transport, *, backend_type, subscribe_timeout: float):
        self._transport = transport
        if not _valid_timeout(subscribe_timeout):
            raise ValueError("subscribe_timeout must be positive")
        self._backend_type = backend_type
        self._subscribe_timeout = subscribe_timeout
        self._notify_serial_lock = asyncio.Lock()

    def supports_backend(self, backend) -> bool:
        return self._backend_type is not None and isinstance(backend, self._backend_type)

    def check_configuration(self) -> None:
        if self._backend_type is None:
            raise RuntimeError(
                "ESPHome backend type is required; use ESPHomeProxy.create_transport()"
            )

    @staticmethod
    def _link_is_down(client, backend) -> bool:
        return (getattr(backend, "is_connected", None) is False
                and getattr(client, "is_connected", None) is False)

    async def disconnect_client(self, client, backend, target) -> None:
        already_down = self.supports_backend(backend) and self._link_is_down(client, backend)
        try:
            await target.disconnect()
        except Exception as exc:
            if (
                not already_down
                or not self._link_is_down(client, backend)
                or getattr(client, "_connected_scanner", None) is not None
            ):
                raise
            try:
                from aioesphomeapi.core import APIConnectionError, ConnectionNotEstablishedAPIError
            except ImportError:
                raise exc from None
            # bleak-esphome can still attempt a remote disconnect after
            # its proxy-loss callback has already closed the local link.
            api_error = exc if isinstance(exc, APIConnectionError) else exc.__cause__
            api_client = getattr(backend, "_client", None)
            if not (
                isinstance(api_error, ConnectionNotEstablishedAPIError)
                or (
                    isinstance(api_error, APIConnectionError)
                    and getattr(api_client, "is_connected", None) is False
                )
            ):
                raise

    async def read_mtu(self, client):
        return getattr(client, "mtu_size", None)

    def _notify_characteristic(self):
        char = self._transport._resolve_notify_characteristic(
            missing="ambiguous or missing 1911 in service 1910",
            unsupported=ValueError, unsupported_message="1911 does not support notifications",
        )
        if any(d.uuid.lower() == CCCD_UUID for d in char.descriptors):
            raise ValueError(
                "1911 has a CCCD; use normal Bleak notify, not this adapter"
            )
        return char

    def _check_notification_target(self, registration, char):
        resource = registration.resource
        if char.handle != resource.handle:
            raise ConnectionLost("ESPHome notification handle changed")
        if isinstance(resource.subscription, tuple) and (
            getattr(registration.client._backend, "_notify_cancels", None) is not resource.registry
            or resource.registry.get(resource.handle) is not resource.subscription
        ):
            resource.cleanup_uncertain = True
            raise ConnectionLost("ESPHome subscription registry changed; disconnect required")

    def _require_esphome_backend(self, client, handle):
        self.check_configuration()
        backend = getattr(client, "_backend", None)
        if not self.supports_backend(backend):
            raise RuntimeError("non-ESPHome BLE backend refused")
        api = getattr(
            getattr(backend, "_client", None), "bluetooth_gatt_start_notify", None
        )
        registry = getattr(backend, "_notify_cancels", None)
        address = getattr(backend, "_address_as_int", None)
        if (
            not callable(api)
            or not isinstance(registry, dict)
            or not isinstance(address, int)
        ):
            raise RuntimeError("ESPHome backend private subscription interface changed")
        if handle in registry:
            raise RuntimeError("1911 already registered in backend")
        return api, registry, address

    async def start_notify(
        self, owner, characteristic: str, callback: Callable[[bytes], None]
    ) -> None:
        """Subscribe through the ESPHome notification path."""
        async with self._notify_serial_lock:
            if not self._transport._owner_is_current(owner):
                raise ConnectionLost(
                    "ESPHome backend changed during notification setup"
                )
            await self._start_notify_locked(owner, characteristic, callback)

    async def _start_notify_locked(
        self, owner, characteristic: str, callback: Callable[[bytes], None]
    ) -> None:
        previous = owner.notification
        if previous is not None and not previous.valid:
            subscription = previous.resource.subscription
            if subscription is not None and not isinstance(subscription, tuple):
                raise ConnectionLost("previous ESPHome subscription requires disconnect")
        if characteristic.lower() != NOTIFY_UUID:
            raise ValueError("ESPHomeNoCCCDTransport supports 1911 notifications only")
        if previous is not None:
            raise RuntimeError("1911 is already subscribed")
        char = self._notify_characteristic()
        if not self._transport._owner_is_current(owner):
            raise ConnectionLost("ESPHome backend changed during notification setup")
        client = owner.client
        api, registry, address = self._require_esphome_backend(client, char.handle)
        loop = asyncio.get_running_loop()
        registration = self._transport._begin_notification(owner, callback)
        registration.resource = resource = _ESPHomeRegistration(char.handle, registry)

        def deliver(packet):
            if isinstance(resource.subscription, tuple):
                self._transport._deliver_notification(registration, packet, _LOGGER)

        def receive(_handle, value):
            # Invalidity is permanent for this registration. Avoid copying and
            # scheduling stale packets; delivery still rechecks the owner.
            if not registration.valid:
                return
            packet = _notification_bytes(value)
            if packet is None:
                return

            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            try:
                # Preserve deferred delivery, without waking our own loop.
                if running_loop is loop:
                    loop.call_soon(deliver, packet)
                else:
                    loop.call_soon_threadsafe(deliver, packet)
            except RuntimeError:
                pass  # Event loop has already closed; do not resurrect callbacks.

        # Using the underlying ESPHome API avoids Bleak's CCCD-writing path.
        # Some async backends suppress CancelledError while finishing an
        # in-progress subscription. Shield the backend task so cancellation of
        # this caller still takes effect immediately. If the backend finishes
        # *after* that cancellation/timeout, dispose its late callback instead
        # of treating the result as an active 1911 subscription.
        deadline = loop.time() + self._subscribe_timeout + 2
        subscription = resource.subscription = asyncio.create_task(
            api(address, resource.handle, receive, timeout=self._subscribe_timeout)
        )
        subscription.add_done_callback(_observe_task_result)

        try:
            if subscription.done() and loop.time() < deadline:
                # An eager start must publish before deferred delivery runs.
                cancel = subscription.result()
            else:
                cancel = await _result_before_deadline(
                    subscription, deadline, "ESPHome subscription timed out"
                )
        except BaseException:
            # Keep the native task and its callback tied to this invalidated
            # registration. Reconnect cannot bypass its eventual cleanup.
            registration.valid = False
            raise
        try:
            cancel = _notify_cleanup(cancel)
        except RuntimeError:
            if self._transport._notification_is_live(registration):
                self._transport._forget_notification(registration)
            else:
                registration.valid = False
            raise
        if not self._transport._notification_is_live(registration):
            registration.valid = False
            raise ConnectionLost(
                "ESPHome notification subscription closed during setup"
            )
        if getattr(client._backend, "_notify_cancels", None) is not registry:
            registration.valid = False
            raise ConnectionLost("ESPHome subscription registry changed during setup")
        try:
            self._check_notification_target(registration, self._notify_characteristic())
        except Exception:
            registration.valid = False
            raise
        if resource.handle in registry:
            # Do not stop notifications by handle: another registration owns it.
            # Retain cleanup ownership until local callback removal succeeds.
            _, remove_callback = cancel
            registration.valid = False
            resource.subscription = cancel
            resource.cleanup_uncertain = True
            remove_callback()
            self._transport._forget_notification(registration)
            raise RuntimeError("1911 subscription registry changed concurrently")
        registry[resource.handle] = cancel
        resource.subscription = cancel

    async def stop_notify(self, owner, characteristic: str) -> None:
        """Stop the registration captured before waiting for its lock."""
        if characteristic.lower() != NOTIFY_UUID:
            raise ValueError("ESPHomeNoCCCDTransport supports 1911 notifications only")
        registration = owner.notification if owner is not None else None
        if registration is None:
            return
        registration.valid = False
        resource = registration.resource
        cleanup = resource.subscription
        if not isinstance(cleanup, tuple):
            return  # The pending start remains owned until disconnect.
        client = registration.client
        handle, registry = resource.handle, resource.registry
        async with self._notify_serial_lock:
            if not self._transport._owns_notification(registration):
                return
            if (getattr(client._backend, "_notify_cancels", None) is not registry
                    or registry.get(handle) is not cleanup):
                resource.cleanup_uncertain = True
                raise ConnectionLost("ESPHome subscription registry changed; disconnect required")
            try:
                if client.is_connected:
                    target = self._transport._resolve(NOTIFY_UUID)
                    if target.handle != handle:
                        resource.cleanup_uncertain = True
                        raise ConnectionLost("ESPHome notification handle changed; disconnect required")
                    await client.stop_notify(target)
            except BaseException:
                # The backend may pop this entry before awaiting its stop.
                # Preserve only our own registration for an explicit retry.
                if (self._transport._owns_notification(registration) and client.is_connected
                        and getattr(client._backend, "_notify_cancels", None) is registry):
                    restored = registry.setdefault(handle, cleanup) is cleanup
                else:
                    restored = False
                resource.cleanup_uncertain |= not restored
                raise
            else:
                self._transport._forget_notification(registration)

    async def finish_client_cleanup(self, owner) -> None:
        # Synchronize with a start/stop that crossed link teardown. Once
        # the link is down, remove only our local callback; never issue a
        # remote stop against a handle that could be reused by another link.
        if owner.notification is None:
            # The closing owner cannot admit a queued start. Without a
            # registration there is no native subscription work to drain.
            return
        loop = asyncio.get_running_loop()
        timeout = self._subscribe_timeout + 2
        deadline = loop.time() + timeout
        lock = self._notify_serial_lock
        acquiring = asyncio.create_task(lock.acquire())
        try:
            await _result_before_deadline(
                acquiring, deadline, "ESPHome subscription cleanup is still pending"
            )
        except BaseException:
            # The acquire may have succeeded in the same turn as cancellation.
            if not acquiring.done():
                acquiring.cancel()
            elif not _task_failed(acquiring):
                lock.release()
            raise
        try:
            registration = owner.notification
            if registration is None or registration.client is not owner.client:
                return
            resource = registration.resource
            subscription = resource.subscription
            if subscription is not None and not isinstance(subscription, tuple):
                if owner.client.is_connected is not False:
                    raise ConnectionLost("ESPHome notification link is still connected")
                await _wait_for_tasks_until(
                    {subscription}, deadline,
                    "ESPHome subscription cleanup is still pending",
                )
                subscription = (None if _task_failed(subscription)
                                else _notify_cleanup(subscription.result()))
            elif not resource.cleanup_uncertain:
                subscription = None
            if subscription is not None:
                # A confirmed link close handles the remote registration. Only
                # remove the local callback when no known registry shows a
                # competing registration, even if the wrapper detached its backend.
                registry = getattr(getattr(owner.client, "_backend", None), "_notify_cancels", None)
                retained_registry = getattr(owner.backend, "_notify_cancels", None)
                for candidate in (resource.registry, retained_registry, registry):
                    if isinstance(candidate, dict) and candidate.get(resource.handle, subscription) is not subscription:
                        raise ConnectionLost("ESPHome notification handle still has another owner")
                _, remove_callback = subscription
                remove_callback()
            self._transport._forget_notification(registration)
        finally:
            lock.release()


class ESPHomeNoCCCDTransport(_BleakClientTransport):
    """ESPHome-only transport for AwoX notifications without a CCCD."""

    def __init__(
        self,
        device,
        *,
        client_factory=None,
        backend_type=None,
        subscribe_timeout: float = 12.0,
    ) -> None:
        super().__init__(device, client_factory=client_factory)
        self._esphome = _ESPHomeSupport(
            self, backend_type=backend_type, subscribe_timeout=subscribe_timeout
        )
