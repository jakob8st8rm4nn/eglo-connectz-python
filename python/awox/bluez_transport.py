"""BlueZ compatibility for the AwoX 1911 notification characteristic."""

from __future__ import annotations

import asyncio
import logging
import re
import sys
from dataclasses import dataclass

from . import _bluez_routing
from .frames import COMMAND_UUID, NOTIFY_UUID
from ._hci_monitor import HciMonitor
from .transport import (
    CCCD_UUID,
    ConnectionLost,
    MissingCharacteristic,
    _await_operation_with_timeout,
    _gatt_bytes,
    _observe_task_result,
    _wait_for_tasks,
)

_LOGGER = logging.getLogger(__name__)


def _load_bluez_backend_type():
    try:
        from bleak.backends.bluezdbus.client import BleakClientBlueZDBus
    except ImportError:
        return None
    return BleakClientBlueZDBus


def _is_att_unlikely_error(exc):
    try:
        from bleak.exc import BleakGATTProtocolError
    except ImportError:
        BleakGATTProtocolError = ()
    if isinstance(exc, BleakGATTProtocolError) and exc.code == 0x0e:
        return True
    # Older Bleak: only the equivalent explicit ATT error, never a generic failure.
    return (getattr(exc, 'dbus_error', None) == 'org.bluez.Error.Failed'
            and 'att error: 0x0e' in str(exc).lower())


def _notify_target(char):
    # Bleak BlueZ uses the D-Bus path, not Python object identity, for GATT I/O.
    obj = getattr(char, "obj", None)
    return char.handle, obj[0] if isinstance(obj, tuple) and obj else None


@dataclass(slots=True)
class _BlueZRegistration:
    target: tuple[int, str | None]
    # During verification, suppress delivery but retain native cleanup ownership.
    mode: str = "starting"
    start: asyncio.Task | None = None


class _BlueZSupport:
    """Use actual connected backend, not the potentially stale advertised source.

    Start a temporary monitor before a possible BlueZ connection. Keep it only
    for a BlueZ fallback; lack of monitor permissions never prevents ordinary
    ESPHome or standard BlueZ notifications. No automatic retries here.
    """
    def __init__(self, transport):
        self._transport = transport
        self._bluez_backend_type = _load_bluez_backend_type() if sys.platform.startswith('linux') else None
        self._monitor = None
        self._monitor_error = None
        self._activation_lock: asyncio.Lock
        self._stop_lock: asyncio.Lock

    def supports_backend(self, backend) -> bool:
        return self._bluez_backend_type is not None and isinstance(backend, self._bluez_backend_type)

    def _close_monitor(self):
        monitor, self._monitor = self._monitor, None
        if monitor is not None:
            monitor.close()

    def close_monitor_after_loss(self):
        try:
            self._close_monitor()
        except Exception:
            _LOGGER.exception("BlueZ monitor cleanup failed after link loss")

    def prepare_connect(self, client):
        """Prepare observation only for a possible local route, before connect."""
        self._monitor_error = None
        if self.supports_backend(getattr(client, "_backend", None)):
            self._start_monitor()

    def _start_monitor(self):
        monitor = HciMonitor(self._transport.device.address)
        try:
            monitor.start()
        except Exception as exc:
            monitor.close()
            self._monitor_error = exc
            _LOGGER.debug('AwoX HCI monitor unavailable: %s', exc)
        else:
            self._monitor = monitor

    def connection_ready(self):
        # Only an admitted BlueZ link needs these independent operation locks.
        self._activation_lock = asyncio.Lock()
        self._stop_lock = asyncio.Lock()

    async def check_before_connect(self, client):
        if self.supports_backend(getattr(client, "_backend", None)):
            await _bluez_routing.check_local_link(client)

    async def connect_client(self, client, owner):
        if self._bluez_backend_type is None or getattr(client, "_backend", None) is not None:
            await client.connect()
        else:
            await _bluez_routing.connect_deferred(
                client, owner, self._start_monitor, self._bluez_backend_type,
            )

    async def read_mtu(self, client):
        backend = client._backend
        try:
            from dbus_fast.constants import MessageType
            from dbus_fast.message import Message

            path = self._transport._resolve(COMMAND_UUID).obj[0]
            if not path.startswith(backend._device_path + "/"):
                return None
            reply = await _await_operation_with_timeout(
                backend._bus.call(Message(
                    destination="org.bluez",
                    path=path,
                    interface="org.freedesktop.DBus.Properties",
                    member="Get",
                    signature="ss",
                    body=["org.bluez.GattCharacteristic1", "MTU"],
                )),
                timeout=1,
            )
            if (
                reply is None
                or reply.message_type != MessageType.METHOD_RETURN
                or reply.signature != "v"
                or len(reply.body) != 1
                or reply.body[0].signature != "q"
            ):
                return None
            return reply.body[0].value
        except Exception as exc:
            _LOGGER.debug("BlueZ ATT MTU unavailable (%s)", type(exc).__name__)
            return None

    def _notify_characteristic(self, characteristic=NOTIFY_UUID):
        if characteristic.lower() != NOTIFY_UUID:
            raise ValueError('BlueZ transport supports 1911 notifications only')
        message = 'missing or ambiguous 1911 notification characteristic'
        return self._transport._resolve_notify_characteristic(
            missing=message, unsupported=MissingCharacteristic, unsupported_message=message,
        )

    def _check_notification_target(self, registration, char):
        if _notify_target(char) != registration.resource.target:
            raise ConnectionLost("BlueZ notification target changed")

    def _require_notification_connection(self, registration):
        if not self._transport._notification_is_live(registration):
            raise ConnectionLost("BlueZ connection changed during notification setup")
        char = self._notify_characteristic()
        self._check_notification_target(registration, char)
        return char

    async def start_notify(self, owner, characteristic, callback):
        char = self._notify_characteristic(characteristic)
        registration = self._transport._begin_notification(owner, callback)
        registration.resource = resource = _BlueZRegistration(_notify_target(char))

        def deliver(value, mode):
            if resource.mode == mode:
                self._transport._deliver_notification(registration, value, _LOGGER)

        try:
            await self._subscribe_bluez(owner, char, registration, deliver)
        except BaseException:
            if self._transport._notification_is_current(registration):
                registration.valid = False
                # A cancelled native StartNotify may already have reached BlueZ.
                # Preserve ownership so stop_notify can still release it.
                if resource.mode not in ('standard', 'verifying'):
                    self._transport._forget_notification(registration)
            raise

    async def _subscribe_bluez(self, owner, char, registration, deliver):
        client = registration.client
        resource = registration.resource
        # Inspect the suspect descriptor BEFORE asking BlueZ to subscribe.
        # A confirmed text descriptor is not a CCCD. Do not write to it.
        descriptors = [d for d in char.descriptors if d.uuid.lower() == CCCD_UUID]
        false_cccd = False
        if len(descriptors) == 1:
            _LOGGER.debug('AwoX %s: checking BlueZ CCCD descriptor', self._transport.device.address)
            try:
                false_cccd = _gatt_bytes(await client.read_gatt_descriptor(descriptors[0].handle)) == b'Status'
            except Exception as exc:
                if not client.is_connected:
                    raise
                _LOGGER.debug('AwoX %s: CCCD inspection inconclusive (%s)', self._transport.device.address, type(exc).__name__)
        char = self._require_notification_connection(registration)
        if false_cccd:
            _LOGGER.debug('AwoX %s: false CCCD confirmed; skip start_notify', self._transport.device.address)
        else:
            resource.mode = 'standard'
            _LOGGER.debug('AwoX %s: trying standard BlueZ start_notify', self._transport.device.address)
            try:
                subscription = self._track_native_task(
                    owner, client.start_notify, char,
                    lambda _sender, data: deliver(data, 'standard'), start=resource,
                )
                try:
                    await asyncio.shield(subscription)
                finally:
                    if subscription.done():
                        resource.start = None
            except Exception as exc:
                if not self._transport._notification_is_live(registration):
                    raise
                if not _is_att_unlikely_error(exc) or not client.is_connected or len(descriptors) != 1:
                    raise
                resource.mode = 'verifying'
                if _gatt_bytes(await client.read_gatt_descriptor(descriptors[0].handle)) != b'Status':
                    raise
            else:
                self._require_notification_connection(registration)
                try:
                    self._close_monitor()
                except Exception as monitor_error:
                    try:
                        await self.stop_notify(owner, NOTIFY_UUID)
                    except Exception as cleanup_error:
                        raise monitor_error from cleanup_error
                    raise
                _LOGGER.info('AwoX %s: standard BlueZ notifications', self._transport.device.address)
                return
        self._require_notification_connection(registration)
        resource.mode = 'starting'
        monitor = self._monitor
        if monitor is None:
            raise RuntimeError('AwoX BlueZ CCCD defect; HCI monitor unavailable') from self._monitor_error
        path = getattr(client._backend, '_device_path', None)
        match = re.fullmatch(r'/org/bluez/hci(\d+)/dev_([0-9A-Fa-f_]+)', path or '')
        if not match or match[2].replace('_', ':').upper() != self._transport.device.address.upper():
            raise RuntimeError('Cannot identify actual BlueZ adapter/device path')
        _LOGGER.debug('AwoX %s: selecting HCI connection on hci%s', self._transport.device.address, match[1])
        await monitor.select_adapter(int(match[1]))
        self._require_notification_connection(registration)
        def lost():
            # HciMonitor._fail() has already closed this monitor. Ignore a
            # callback for a superseded registration or physical owner.
            if (self._transport._owner_is_current(owner) and self._monitor is monitor
                    and self._transport._owns_notification(registration)):
                self._monitor = None
                self._transport._report_loss(owner)

        monitor.subscribe(resource.target[0], lambda data: deliver(data, 'hci'), lost)
        resource.mode = 'hci'
        _LOGGER.info('AwoX %s: BlueZ CCCD defect; using passive HCI notifications on hci%s', self._transport.device.address, match[1])

    async def write(self, registration, characteristic, data, response, write):
        if (
            registration is not None and registration.resource.mode == 'hci'
            and characteristic.lower() == NOTIFY_UUID
            and data == b'\x01'
        ):
            monitor = self._monitor

            def check_owner():
                if (
                    self._monitor is not monitor
                    or not self._transport._notification_is_live(registration)
                    or monitor.error is not None
                ):
                    raise ConnectionLost("HCI subscription changed during activation")

            if monitor is None:
                raise ConnectionLost('HCI monitor unavailable')
            async with self._activation_lock:
                check_owner()
                # Observe the TX once per subscription to learn the value handle.
                observe = monitor.value_handle is None
                if observe:
                    monitor.activation_pending = True
                try:
                    await write(characteristic, data, response)
                    check_owner()
                    if observe:
                        await _await_operation_with_timeout(monitor.activation_seen.wait(), timeout=2)
                        check_owner()
                        self._transport._check_activation_target(self._transport._owner, registration)
                        if monitor.value_handle is None:
                            raise ConnectionLost('HCI activation not observed on selected peer')
                finally:
                    if (observe and self._monitor is monitor
                            and self._transport._notification_is_current(registration)):
                        monitor.activation_pending = False
        else:
            await write(characteristic, data, response)

    async def stop_notify(self, owner, characteristic):
        if characteristic.lower() != NOTIFY_UUID:
            raise ValueError('BlueZ transport supports 1911 notifications only')
        registration = owner.notification
        if registration is None:
            self._notify_characteristic()
            return
        registration.valid = False
        resource = registration.resource
        if resource.mode in ('starting', 'hci'):
            self._notify_characteristic()
            self._transport._forget_notification(registration)
            if resource.mode == 'hci' and self._monitor is not None:
                self._monitor.unsubscribe()
        elif resource.mode in ('standard', 'verifying'):
            stop = self._track_native_task(
                owner, self._stop_native_notify, registration, self._stop_lock
            )
            await asyncio.shield(stop)

    async def _stop_native_notify(self, registration, lock):
        client = registration.client
        resource = registration.resource
        async with lock:
            if resource.start is not None:
                if not self._transport._owns_notification(registration):
                    return
                # Observe the start without transferring our cancellation to it.
                await asyncio.wait({resource.start})
            if not self._transport._owns_notification(registration) or not client.is_connected:
                return
            char = self._notify_characteristic()
            if _notify_target(char) != resource.target:
                raise ConnectionLost("BlueZ notification target changed; disconnect required")
            try:
                await client.stop_notify(char)
            except Exception as exc:
                if (
                    getattr(exc, "dbus_error", None) != "org.bluez.Error.Failed"
                    or getattr(exc, "dbus_error_details", None) != "No notify session started"
                ):
                    raise
            self._transport._forget_notification(registration)
            resource.start = None

    def _track_native_task(self, owner, operation, *args, start=None):
        def publish(task):
            # Reentrant cleanup may already have requested cancellation.
            owner.native_tasks.setdefault(task, False)
            if start is not None:
                start.start = task

        async def run():
            # Eager execution can invoke callbacks before create_task returns.
            publish(asyncio.current_task())
            return await operation(*args)

        def finished(task):
            owner.native_tasks.pop(task, None)
            _observe_task_result(task)

        task = asyncio.create_task(run())
        if task.done():
            finished(task)
        else:
            # Normal tasks must be owned even before their first execution.
            publish(task)
            task.add_done_callback(finished)
        return task

    async def finish_client_cleanup(self, owner) -> None:
        tasks = tuple(owner.native_tasks)
        if tasks:
            # Cancel once; retries only wait for the already requested teardown.
            for task in tasks:
                if not owner.native_tasks[task]:
                    owner.native_tasks[task] = True
                    task.cancel()
            await _wait_for_tasks(tasks, 1, "BlueZ notification cleanup did not complete")
