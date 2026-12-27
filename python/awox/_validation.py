"""Small shared checks for mesh addresses and local timing inputs; no I/O."""

import math
from itertools import islice


DEFAULT_REPLY_TIMEOUT = 15.0
MAX_LAMP_GROUPS = 7


class DeviceMappingChanged(ValueError):
    """An individual target or pending operation belongs to an obsolete mapping."""


def _valid_timeout(value, *, maximum=None) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return (
            math.isfinite(value) and value > 0 and (maximum is None or value <= maximum)
        )
    except OverflowError:
        return False  # Python integers need not fit the float used by timers.


def _valid_observation_timestamp(value) -> bool:
    """Scanner timestamps: preserve integers, reject non-finite floats and other types."""
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _validate_received_at(value):
    """Accept None or a finite numeric monotonic timestamp, including zero."""
    if value is None:
        return None
    try:
        valid = type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError("received_at must be a finite number or None")
    return value


def is_valid_group_address(value: object) -> bool:
    """Return whether value is an ordinary native group address."""
    return type(value) is int and 0x8000 <= value <= 0x80FF


def validate_lamp_groups(addresses: list[int] | tuple[int, ...]) -> tuple[int, ...]:
    """Validate and freeze a complete desired lamp membership list.

    The native membership interface supports up to seven distinct ordinary
    group addresses. Preserve order; an empty list is valid. Do not apply
    this policy to raw device replies or generic group-list frame encoding.
    """
    if not isinstance(addresses, (list, tuple)):
        raise TypeError("group addresses must be a list or tuple of integers")
    groups = tuple(islice(addresses, MAX_LAMP_GROUPS + 1))
    if len(groups) > MAX_LAMP_GROUPS:
        raise ValueError(f"a lamp supports at most {MAX_LAMP_GROUPS} group memberships")
    if not all(is_valid_group_address(address) for address in groups):
        raise ValueError("lamp group addresses must be integers in 0x8000..0x80FF")
    if len(set(groups)) != len(groups):
        raise ValueError("lamp group addresses must be distinct")
    return groups


def is_valid_unicast_mesh_id(value: object) -> bool:
    """Return whether value is an individual mesh device ID."""
    return type(value) is int and 1 <= value <= 0xFFFE and not is_valid_group_address(value)


def _valid_device_address(value: object, *, allow_zero: bool = False) -> bool:
    """Individual address with an explicit factory address-zero exception."""
    return is_valid_unicast_mesh_id(value) or (
        allow_zero and type(value) is int and value == 0
    )


def _valid_mesh_destination(value, *, allow_zero: bool = False) -> bool:
    """Explicit destination, including groups and broadcast; zero only if enabled."""
    return type(value) is int and (0 if allow_zero else 1) <= value <= 0xFFFF
