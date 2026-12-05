"""HA route hooks and local-link admission, without connection state."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import is_dataclass, replace

from .transport import CommunicationError, ConnectionLost, _await_operation_with_timeout

_EXISTING_BLUEZ_LINK = "Cannot open an AwoX session on an existing BlueZ BLE connection"
_UNKNOWN_BLUEZ_LINK = "Cannot verify ownership of the selected BlueZ BLE connection"


@contextmanager
def _override_method(client, name, method):
    """Restore the instance override (or class lookup) on every exit path."""
    namespace = vars(client)
    had_override = name in namespace
    original = namespace.get(name)
    setattr(client, name, method)
    try:
        yield
    finally:
        if had_override:
            setattr(client, name, original)
        else:
            delattr(client, name)


@contextmanager
def capture_ha_backend(client, owner, remember_backend, *, esp_only=None):
    """Validate the selected backend before Connect and retain owned backends."""
    name = "_async_get_best_available_backend_and_device"
    select = getattr(client, name, None)
    if not callable(select):
        yield
        return

    def select_owned_route(*args, **kwargs):
        route = select(*args, **kwargs)
        factory = getattr(route, "client", None)
        if not is_dataclass(route) or not callable(factory):
            return route

        def create_backend(*args, **kwargs):
            backend = factory(*args, **kwargs)
            if esp_only is not None and not esp_only.supports_backend(backend):
                # HA has not assigned this backend or started a native connect.
                owner.client = None
                owner.close_required = False
                raise RuntimeError("non-ESPHome BLE backend refused")
            remember_backend(owner, backend)
            return backend

        return replace(route, client=create_backend)

    with ExitStack() as overrides:
        candidate_name = "_async_get_backend_for_ble_device"
        select_candidate = getattr(client, candidate_name, None)
        if esp_only is not None and callable(select_candidate):
            from habluetooth.wrappers import device_source

            def select_proxy_candidate(manager, scanner, device):
                # HA allocates local slots within candidate selection.
                if device_source(device):
                    return select_candidate(manager, scanner, device)
                return None

            overrides.enter_context(_override_method(client, candidate_name, select_proxy_candidate))
        overrides.enter_context(_override_method(client, name, select_owned_route))
        yield


async def check_local_link(client):
    """Reject an existing or unverifiable local link before acquiring ownership."""
    backend = client._backend
    if client.is_connected:
        raise CommunicationError(_EXISTING_BLUEZ_LINK)
    connected = await _await_operation_with_timeout(_direct_bluez_link_state(backend), timeout=1)
    if connected is None or connected:
        raise CommunicationError(_UNKNOWN_BLUEZ_LINK if connected is None else _EXISTING_BLUEZ_LINK)


async def _bluez_manager():
    from bleak.backends.bluezdbus.manager import get_global_bluez_manager

    return await get_global_bluez_manager()


async def _direct_bluez_link_state(backend):
    path = getattr(backend, "_device_path", None)
    if not path:
        resolve_path = getattr(backend, "_get_device_path", None)
        if callable(resolve_path):
            path = await resolve_path()
    # An unverifiable path cannot be admitted, even with a running manager.
    if not isinstance(path, str) or not path:
        return None
    return _bluez_link_state(await _bluez_manager(), path)


def _bluez_link_state(manager, path):
    if manager is None or not isinstance(path, str) or not path:
        return None
    try:
        # is_connected() also returns False when the property is missing.
        connected = manager._get_device_property(path, "org.bluez.Device1", "Connected")
    except Exception:
        return None
    return connected if type(connected) is bool else None


async def connect_deferred(client, owner, start_monitor, bluez_backend_type):
    """Guard HA candidate selection before it reserves a local slot."""
    # Check each local candidate before HA reserves its connection slot.
    candidate_name = "_async_get_backend_for_ble_device"
    select_candidate = getattr(client, candidate_name, None)
    rejected = None
    route_selected = monitor_attempted = False

    try:
        if not callable(select_candidate):
            rejected = "A deferred Bluetooth client must expose route selection or supply a selected backend"
            raise CommunicationError(rejected)
        from habluetooth.wrappers import device_source

        try:
            bluez = await _await_operation_with_timeout(_bluez_manager(), timeout=1)
        except Exception:
            bluez = None
        if owner.phase != "opening":
            raise ConnectionLost("BLE connection replaced during route preflight")

        def check_candidate(manager, scanner, device):
            nonlocal rejected, route_selected, monitor_attempted
            local = not device_source(device)
            if local:
                details = device.details
                path = details.get("path") if isinstance(details, dict) else None
                connected = _bluez_link_state(bluez, path)
                if connected is None or connected:
                    rejected = _UNKNOWN_BLUEZ_LINK if connected is None else _EXISTING_BLUEZ_LINK
                    return None
            if owner.phase != "opening":
                raise ConnectionLost("BLE connection replaced during route selection")
            if not monitor_attempted:
                connector = getattr(getattr(scanner, "connector", None), "client", None)
                if local or not isinstance(connector, type) or issubclass(connector, bluez_backend_type):
                    monitor_attempted = True
                    start_monitor()
            route = select_candidate(manager, scanner, device)
            if route is not None:
                route_selected = True
            return route

        with _override_method(client, candidate_name, check_candidate):
            try:
                await client.connect()
            except Exception as exc:
                if rejected and not route_selected and getattr(client, "_backend", None) is None:
                    raise CommunicationError(rejected) from exc
                raise
    finally:
        if rejected and not route_selected and getattr(client, "_backend", None) is None:
            # No selected route belongs to this attempt. Do not disconnect
            # a foreign local link merely because we rejected its candidate.
            owner.client = None
