"""Private fixture helpers for tests that exercise an already connected client."""

from awox._bleak_client import _ConnectionOwner


def seed_client(transport, client, *, phase="active"):
    assert transport._owner is None
    transport._owner = _ConnectionOwner(
        client=client, phase=phase, close_required=True, support=transport._select_support(getattr(client, "_backend", None)),
        backend=getattr(client, "_backend", None),
    )


def active_notify_handle(transport):
    registration = transport._notification
    if registration is not None and isinstance(registration.resource.subscription, tuple):
        return registration.resource.handle
    return None
